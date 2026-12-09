"""Interactive run manager and web confirmation bridge for the Admin API (B21)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from tgagent.agent.events import AgentEvent, EventKind
from tgagent.agent.runtime import AgentRuntime
from tgagent.observability.redaction import redact_text
from tgagent.security.confirm import (
    ApprovalBinding,
    ConfirmationOutcome,
    ConfirmationProvider,
    ConfirmationRequest,
)

RunStatus = Literal["running", "waiting_approval", "completed", "failed", "cancelled"]


def _redact_obj(value: Any, secret_values: set[str]) -> Any:
    """Recursively redact secrets in strings, lists, and dicts."""
    if isinstance(value, str):
        redacted = redact_text(value)
        for secret in secret_values:
            if secret and secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted
    if isinstance(value, list):
        return [_redact_obj(v, secret_values) for v in value]
    if isinstance(value, dict):
        return {str(k): _redact_obj(v, secret_values) for k, v in value.items()}
    return value


@dataclass(slots=True)
class AdminRunRecord:
    """In-memory state and event stream for a single Admin API agent run."""

    run_id: str
    prompt: str
    actor_id: str
    locale: str
    conversation_id: str | None = None
    account_id: str | None = None
    status: RunStatus = "running"
    answer: str = ""
    error: str = ""
    stopped_because: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    pending_approval_ids: list[str] = field(default_factory=list)
    task: asyncio.Task[Any] | None = field(default=None, repr=False, compare=False)
    _condition: asyncio.Condition = field(
        default_factory=asyncio.Condition, repr=False, compare=False
    )

    async def notify_waiters(self) -> None:
        """Wake listeners waiting for new run events or completion."""
        async with self._condition:
            self._condition.notify_all()

    async def wait_for_update(self) -> None:
        """Wait for a state or event update."""
        async with self._condition:
            await self._condition.wait()

    def to_dict(self) -> dict[str, Any]:
        """Serialize run state for Admin API responses."""
        return {
            "run_id": self.run_id,
            "prompt": self.prompt,
            "actor_id": self.actor_id,
            "locale": self.locale,
            "conversation_id": self.conversation_id,
            "account_id": self.account_id,
            "status": self.status,
            "answer": self.answer,
            "error": self.error,
            "stopped_because": self.stopped_because,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "pending_approval_ids": list(self.pending_approval_ids),
            "events": list(self.events),
        }


class WebConfirmationProvider:
    """ConfirmationProvider that bridges ``confirm`` calls to AdminApprovalStore."""

    interactive: bool = True

    def __init__(
        self,
        *,
        approvals: Any,
        run_record: AdminRunRecord,
        actor_id: str,
        on_state_change: Callable[[], Any] | None = None,
    ) -> None:
        self._approvals = approvals
        self._run = run_record
        self._actor_id = actor_id
        self._on_state_change = on_state_change

    async def confirm(self, request: ConfirmationRequest) -> ConfirmationOutcome:
        """Register a pending approval and suspend until resolved or timed out."""
        approval_id = f"apr-{uuid4().hex[:12]}"
        effective_actor = request.actor_id or self._actor_id
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=request.ttl_seconds)
            if request.ttl_seconds is not None and request.ttl_seconds > 0
            else None
        )
        pending = self._approvals.add(
            approval_id=approval_id,
            method=request.method,
            target=request.target,
            summary=request.summary or request.render(),
            run_id=self._run.run_id,
            argument_digest=request.argument_digest,
            actor_id=effective_actor,
            expires_at=expires_at,
        )
        self._run.pending_approval_ids.append(approval_id)
        prev_status = self._run.status
        self._run.status = "waiting_approval"
        self._run.events.append(
            {
                "kind": EventKind.CONFIRMATION_REQUESTED.value,
                "timestamp": datetime.now(UTC).isoformat(),
                "text": request.summary or request.method,
                "data": {
                    "approval_id": approval_id,
                    "method": request.method,
                    "target": request.target,
                    "risk": request.risk.value,
                },
            }
        )
        await self._run.notify_waiters()
        if self._on_state_change is not None:
            self._on_state_change()

        try:
            wait_coro = pending.wait()
            if request.ttl_seconds is not None and request.ttl_seconds > 0:
                await asyncio.wait_for(wait_coro, timeout=request.ttl_seconds)
            else:
                await wait_coro
        except TimeoutError:
            self._approvals.resolve(
                approval_id,
                approved=False,
                actor_id="system:timeout",
                reason="Confirmation timed out.",
            )
            return ConfirmationOutcome(approved=False, reason="Confirmation timed out.")
        finally:
            if approval_id in self._run.pending_approval_ids:
                self._run.pending_approval_ids.remove(approval_id)
            if not self._run.pending_approval_ids and self._run.status == "waiting_approval":
                self._run.status = prev_status
            await self._run.notify_waiters()

        if pending.status == "approved":
            binding = ApprovalBinding(
                method_key=request.method,
                argument_digest=request.argument_digest,
                actor_id=request.actor_id,
                target=request.target,
                expires_at=expires_at,
            )
            return ConfirmationOutcome(
                approved=True,
                reason=pending.reason or "Approved in Web UI.",
                binding=binding,
            )
        return ConfirmationOutcome(
            approved=False,
            reason=pending.reason or "Denied in Web UI.",
        )


class AdminRunManager:
    """Coordinates interactive AgentRuntime runs triggered through Admin API."""

    def __init__(
        self,
        *,
        runtime_factory: Callable[[ConfirmationProvider | None, str | None], AgentRuntime],
        approvals: Any,
        secret_values: set[str] | None = None,
    ) -> None:
        self._runtime_factory = runtime_factory
        self._approvals = approvals
        self._secret_values: set[str] = set(secret_values or ())
        self._runs: dict[str, AdminRunRecord] = {}

    def set_secrets(self, secrets: set[str]) -> None:
        self._secret_values = set(secrets)

    def get_run(self, run_id: str) -> AdminRunRecord | None:
        return self._runs.get(run_id)

    def list_runs(self, *, limit: int = 50) -> list[AdminRunRecord]:
        items = list(self._runs.values())
        items.reverse()
        return items[:limit]

    async def start_run(
        self,
        prompt: str,
        *,
        actor_id: str,
        locale: str,
        conversation_id: str | None = None,
        account_id: str | None = None,
    ) -> AdminRunRecord:
        """Start an asynchronous AgentRuntime run and return its initial record."""
        run_id = f"run-{uuid4().hex[:12]}"
        record = AdminRunRecord(
            run_id=run_id,
            prompt=_redact_obj(prompt, self._secret_values),
            actor_id=actor_id,
            locale=locale,
            conversation_id=conversation_id,
            account_id=account_id,
        )
        self._runs[run_id] = record

        provider = WebConfirmationProvider(
            approvals=self._approvals,
            run_record=record,
            actor_id=actor_id,
        )

        async def _execute() -> None:
            runtime = self._runtime_factory(provider, account_id)

            async def _on_event(event: AgentEvent) -> None:
                payload = {
                    "kind": event.kind.value,
                    "timestamp": event.timestamp.isoformat(),
                    "text": _redact_obj(event.text, self._secret_values),
                    "data": _redact_obj(event.data, self._secret_values),
                }
                record.events.append(payload)
                await record.notify_waiters()

            try:
                admin_loc: Literal["ru", "en"] = "en" if locale == "en" else "ru"
                result = await runtime.run(
                    prompt,
                    conversation_id=conversation_id,
                    interactive=True,
                    on_event=_on_event,
                    admin_session=True,
                    admin_locale=admin_loc,
                )
                record.conversation_id = result.conversation_id or record.conversation_id
                record.answer = _redact_obj(result.answer, self._secret_values)
                record.stopped_because = result.stopped_because
                if result.cancelled:
                    record.status = "cancelled"
                elif result.stopped_because and result.errors:
                    record.status = "failed"
                    record.error = _redact_obj("; ".join(result.errors), self._secret_values)
                else:
                    record.status = "completed"
            except asyncio.CancelledError:
                record.status = "cancelled"
            except Exception as exc:  # noqa: BLE001 - capture run failure cleanly
                record.status = "failed"
                record.error = _redact_obj(str(exc), self._secret_values)
            finally:
                record.finished_at = datetime.now(UTC)
                await record.notify_waiters()

        record.task = asyncio.create_task(_execute())
        return record

    async def shutdown(self) -> None:
        """Cancel any active run tasks cleanly."""
        tasks = [r.task for r in self._runs.values() if r.task is not None and not r.task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
