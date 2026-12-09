"""The task scheduler.

A single asyncio loop that wakes on a tick, asks storage which tasks are due,
claims each one atomically, and runs it through the agent. Deliberately built
here rather than pulled in:

* **Tasks are data, not pickled callables.** APScheduler's persistent job stores
  serialise Python objects, which breaks across upgrades and is a deserialisation
  risk. A row here is an id, a cron string, and a prompt — inspectable with
  ``sqlite3``, safe to restore into a different build.
* **Claiming is a database compare-and-swap**, so two processes pointed at the
  same database cannot double-fire a task.
* **Misfires are explicit.** A run more than ``misfire_grace`` seconds late is
  skipped and rescheduled rather than fired, so a laptop waking after a weekend
  does not run seven "daily summaries" back to back.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from tgagent.config.settings import SchedulerSettings
from tgagent.observability.logging import get_logger
from tgagent.scheduler.triggers import next_run_after
from tgagent.security.consent import ConsentStore
from tgagent.storage.base import TaskRepository
from tgagent.storage.models import ScheduledTask, ScheduleKind, TaskStatus

log = get_logger(__name__)

#: ``async (task) -> summary text``. Supplied by the composition root so the
#: scheduler has no dependency on the agent runtime.
TaskRunner = Callable[[ScheduledTask], Awaitable[str]]
Clock = Callable[[], datetime]


@dataclass(slots=True, frozen=True)
class TaskLifecycleEvent:
    """Structured runtime event emitted for durable task state transitions."""

    event_type: str
    task_id: str
    task_name: str
    timestamp: datetime
    status: TaskStatus | None = None
    attempt: int = 0
    idempotency_key: str | None = None
    detail: str | None = None


EventSink = Callable[[TaskLifecycleEvent], Awaitable[None] | None]


class Scheduler:
    """Runs due tasks, one asyncio task per execution, bounded by a semaphore."""

    def __init__(
        self,
        tasks: TaskRepository,
        runner: TaskRunner,
        settings: SchedulerSettings,
        *,
        clock: Clock | None = None,
        consent_store: ConsentStore | None = None,
        consent_purpose: str = "scheduler",
        instance_id: str | None = None,
        event_sink: EventSink | None = None,
    ) -> None:
        self._tasks = tasks
        self._runner = runner
        self._settings = settings
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._consent_store = consent_store
        self._consent_purpose = consent_purpose
        self._instance_id = instance_id or f"scheduler-{uuid.uuid4().hex[:8]}"
        self._event_sink = event_sink
        self._loop_task: asyncio.Task[None] | None = None
        self._running: set[asyncio.Task[None]] = set()
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._stopping = asyncio.Event()
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_tasks)

    @property
    def active(self) -> int:
        return len(self._running)

    @property
    def running(self) -> bool:
        """Whether the tick loop is actually alive.

        Asked by anything that reports "is my scheduled work going to happen?" —
        a question that used to be unanswerable from inside the process, which is
        how a task could sit enabled and due for hours without firing.
        """
        return self._loop_task is not None and not self._loop_task.done()

    # ------------------------------------------------------------ lifecycle --
    async def start(self) -> None:
        if not self._settings.enabled:
            log.info("scheduler.disabled")
            return
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stopping.clear()
        await self.reconcile()
        self._loop_task = asyncio.create_task(self._loop(), name="scheduler")
        log.info("scheduler.started", tick_interval=self._settings.tick_interval)

    async def stop(
        self,
        *,
        drain: bool = True,
        # A budget for draining in-flight work, not a cancellation scope, so the
        # usual "async functions should not take a timeout" guidance is inverted
        # here: the caller genuinely wants to bound how long shutdown waits.
        timeout: float = 30.0,  # noqa: ASYNC109
    ) -> None:
        """Stop ticking and, by default, let in-flight tasks finish."""
        self._stopping.set()
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None

        if self._running:
            if drain:
                log.info("scheduler.draining", active=len(self._running))
                _finished, pending = await asyncio.wait(self._running, timeout=timeout)
                for task in pending:
                    task.cancel()
            else:
                for task in self._running:
                    task.cancel()
            await asyncio.gather(*self._running, return_exceptions=True)

        log.info("scheduler.stopped")

    async def _emit(
        self,
        event_type: str,
        task: ScheduledTask,
        *,
        status: TaskStatus | None = None,
        detail: str | None = None,
    ) -> None:
        if self._event_sink is None:
            return
        event = TaskLifecycleEvent(
            event_type=event_type,
            task_id=task.id,
            task_name=task.name,
            timestamp=self._clock(),
            status=status if status is not None else task.last_status,
            attempt=task.attempt,
            idempotency_key=task.idempotency_key,
            detail=detail,
        )
        result = self._event_sink(event)
        if inspect.isawaitable(result):
            await result

    async def cancel_task(
        self,
        task_id: str,
        *,
        cancelled_by: str = "owner",
        reason: str | None = None,
    ) -> bool:
        """Cancel a scheduled or currently running task on behalf of the owner."""
        now = self._clock()
        task = await self._tasks.get(task_id)
        cancelled = await self._tasks.cancel(
            task_id, cancelled_by=cancelled_by, now=now, reason=reason
        )
        active_runner = self._active_tasks.get(task_id)
        if active_runner is not None and not active_runner.done():
            active_runner.cancel()
        if cancelled and task is not None:
            task.last_status = TaskStatus.CANCELLED
            task.cancelled_at = now
            task.cancelled_by = cancelled_by
            await self._emit("task.cancelled", task, status=TaskStatus.CANCELLED, detail=reason)
        return cancelled

    async def reconcile(self) -> int:
        """Recover stale leases and give enabled tasks a ``next_run_at``."""
        now = self._clock()
        repaired = 0

        recovered = await self._tasks.recover_stale_leases(now)
        for task in recovered:
            repaired += 1
            if task.last_status is TaskStatus.UNKNOWN_EFFECT:
                await self._emit(
                    "task.unknown_effect",
                    task,
                    status=TaskStatus.UNKNOWN_EFFECT,
                    detail=task.last_error,
                )
            elif task.last_status is TaskStatus.FAILED:
                await self._emit(
                    "task.failed",
                    task,
                    status=TaskStatus.FAILED,
                    detail=task.last_error,
                )
            else:
                await self._emit(
                    "task.recovered",
                    task,
                    status=TaskStatus.PENDING,
                    detail=task.last_error,
                )

        for task in await self._tasks.list_all(enabled_only=True):
            if task.next_run_at is not None:
                continue
            if task.last_status in (
                TaskStatus.RUNNING,
                TaskStatus.UNKNOWN_EFFECT,
                TaskStatus.CANCELLED,
            ):
                continue
            if task.kind is ScheduleKind.ONCE and task.run_count > 0:
                continue
            task.next_run_at = next_run_after(task.kind, task.expression, task.timezone, now)
            if task.next_run_at is None:
                task.enabled = False
            await self._tasks.update(task)
            repaired += 1
        if repaired:
            log.info("scheduler.reconciled", tasks=repaired)
        return repaired

    # ----------------------------------------------------------------- loop --
    async def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("scheduler.tick_failed", error=str(exc), exc_info=True)

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=self._settings.tick_interval)

    async def _check_consent(self, task: ScheduledTask, now: datetime) -> tuple[bool, str]:
        if self._consent_store is None or (task.consent_ref is None and not task.scope_key):
            return True, ""
        if task.consent_ref is None:
            return False, "Missing consent reference for scoped scheduled task."
        record = self._consent_store.get(task.consent_ref)
        if record is None:
            return False, f"Consent record {task.consent_ref!r} not found."
        scope_parts: dict[str, str] = {}
        for part in task.scope_key.split("|"):
            sep = ":" if ":" in part else ("=" if "=" in part else "")
            if not sep:
                continue
            key, val = part.split(sep, 1)
            cleaned = val.strip()
            if cleaned and cleaned != "*":
                scope_parts[key.strip().casefold()] = cleaned
        return record.permits(
            actor_id=scope_parts.get("actor") or scope_parts.get("participant") or task.owner,
            chat_id=scope_parts.get("chat"),
            purpose=self._consent_purpose,
            profile_id=scope_parts.get("profile") or "default",
            account_id=scope_parts.get("account") or "default",
            now=now,
        )

    async def tick(self) -> int:
        """Fire everything currently due. Returns how many were started."""
        now = self._clock()
        due = await self._tasks.due(now, limit=self._settings.max_concurrent_tasks * 2)
        started = 0

        for task in due:
            if self._stopping.is_set():
                break
            if task.last_status in (TaskStatus.UNKNOWN_EFFECT, TaskStatus.CANCELLED):
                continue

            if task.expires_at is not None and now >= task.expires_at:
                task.enabled = False
                task.next_run_at = None
                task.last_error = "Task expired before execution."
                task.revision += 1
                await self._tasks.update(task)
                await self._emit("task.expired", task, detail=task.last_error)
                continue

            consent_ok, consent_reason = await self._check_consent(task, now)
            if not consent_ok:
                task.last_run_at = now
                task.last_status = TaskStatus.FAILED
                task.last_error = consent_reason
                task.revision += 1
                if task.kind is ScheduleKind.ONCE:
                    task.enabled = False
                    task.next_run_at = None
                elif task.enabled:
                    task.next_run_at = next_run_after(
                        task.kind, task.expression, task.timezone, now
                    )
                await self._tasks.update(task)
                await self._emit(
                    "task.consent_blocked",
                    task,
                    status=TaskStatus.FAILED,
                    detail=consent_reason,
                )
                continue

            trigger_stamp = task.next_run_at.isoformat() if task.next_run_at else now.isoformat()
            idempotency_key = f"{task.id}:rev{task.revision}:{trigger_stamp}"
            if not await self._tasks.claim(
                task.id,
                now,
                lease_owner=self._instance_id,
                lease_seconds=self._settings.lease_duration_seconds,
                idempotency_key=idempotency_key,
            ):
                # Another scheduler took it, duplicate trigger, or it was disabled.
                continue

            claimed = await self._tasks.get(task.id) or task
            if self._is_misfire(task, now):
                log.warning(
                    "scheduler.misfire_skipped",
                    task=task.name,
                    was_due=task.next_run_at.isoformat() if task.next_run_at else None,
                )
                await self._finish(claimed, TaskStatus.SKIPPED, error="Missed its window.")
                continue

            await self._emit("task.claimed", claimed, status=TaskStatus.RUNNING)
            runner = asyncio.create_task(self._execute(claimed), name=f"task:{task.name}")
            self._running.add(runner)
            self._active_tasks[task.id] = runner

            def _cleanup(done_task: asyncio.Task[None], tid: str = task.id) -> None:
                self._running.discard(done_task)
                if self._active_tasks.get(tid) is done_task:
                    self._active_tasks.pop(tid, None)

            runner.add_done_callback(_cleanup)
            started += 1

        return started

    def _is_misfire(self, task: ScheduledTask, now: datetime) -> bool:
        grace = self._settings.misfire_grace
        if grace <= 0 or task.next_run_at is None:
            return False
        return (now - task.next_run_at).total_seconds() > grace

    async def _execute(self, task: ScheduledTask) -> None:
        async with self._semaphore:
            log.info("scheduler.task_started", task=task.name)
            status = TaskStatus.SUCCEEDED
            error: str | None = None
            try:
                # Pass an isolated copy so runner mutations cannot alter owner intent/scope.
                summary = await self._runner(replace(task))
                log.info("scheduler.task_finished", task=task.name, summary=summary[:200])
            except asyncio.CancelledError:
                current = await self._tasks.get(task.id)
                if current is not None and current.last_status is TaskStatus.CANCELLED:
                    status = TaskStatus.CANCELLED
                    error = current.last_error
                else:
                    status, error = TaskStatus.FAILED, "Cancelled during shutdown."
                raise
            except Exception as exc:  # noqa: BLE001 - recorded, never propagated
                status = TaskStatus.FAILED
                error = f"{type(exc).__name__}: {exc}"
                log.error("scheduler.task_failed", task=task.name, error=error)
            finally:
                with contextlib.suppress(Exception):
                    await self._finish(task, status, error=error)

    async def _finish(self, task: ScheduledTask, status: TaskStatus, *, error: str | None) -> None:
        """Record the outcome and compute the next fire time."""
        now = self._clock()
        # Re-read: the row may have been cancelled, marked unknown_effect, or edited
        # while running; terminal cancellation and unknown_effect must not be overwritten.
        current = await self._tasks.get(task.id) or task
        if current.last_status in (TaskStatus.CANCELLED, TaskStatus.UNKNOWN_EFFECT):
            return

        current.last_run_at = now
        current.last_status = status
        current.last_error = error
        current.lease_owner = None
        current.lease_until = None
        current.revision += 1
        if status is not TaskStatus.SKIPPED:
            current.run_count += 1

        if current.kind is ScheduleKind.ONCE:
            current.enabled = False
            current.next_run_at = None
        elif current.enabled:
            current.next_run_at = next_run_after(
                current.kind, current.expression, current.timezone, now
            )

        await self._tasks.update(current)
        event_map = {
            TaskStatus.SUCCEEDED: "task.succeeded",
            TaskStatus.FAILED: "task.failed",
            TaskStatus.SKIPPED: "task.skipped",
            TaskStatus.CANCELLED: "task.cancelled",
            TaskStatus.UNKNOWN_EFFECT: "task.unknown_effect",
        }
        event_name = event_map.get(status)
        if event_name is not None:
            await self._emit(event_name, current, status=status, detail=error)
