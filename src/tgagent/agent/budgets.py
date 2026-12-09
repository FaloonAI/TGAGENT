"""Per-run and aggregate quotas, atomic reservations, and conservative usage accounting (B14)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from tgagent.errors import RuntimeLimitExceeded
from tgagent.llm.base import Usage


@dataclass(slots=True, frozen=True)
class QuotaConfig:
    """Aggregate quota limits across a scope (profile, account, or global)."""

    max_total_tokens: int | None = None
    max_concurrent_reservations: int | None = None
    max_tool_calls: int | None = None


@dataclass(slots=True)
class BudgetReservation:
    """An atomic in-flight token reservation against a :class:`QuotaLedger`."""

    reservation_id: str
    scope_key: str
    reserved_tokens: int
    committed: bool = False
    released: bool = False


@dataclass(slots=True, frozen=True)
class QuotaSnapshot:
    """Read-only view of committed and reserved usage for a scope."""

    scope_key: str
    committed_tokens: int
    reserved_tokens: int
    remaining_tokens: int | None
    active_reservations: int
    tool_calls: int


@dataclass(slots=True, frozen=True)
class ReconciledUsage:
    """Reconciled reported vs conservative estimated token usage."""

    input_tokens: int
    output_tokens: int
    estimated_input_tokens: int
    estimated_output_tokens: int
    source: str  # "reported" | "estimated_conservative"

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def reconcile_usage(
    *,
    reported: Usage,
    estimated_input: int,
    estimated_output: int,
) -> ReconciledUsage:
    """Reconcile provider-reported usage with conservative local estimates.

    If a mock or gateway omits usage (reports 0 when non-empty content existed),
    conservatively fall back to the local estimate so quotas cannot be bypassed.
    """
    est_in = max(0, estimated_input)
    est_out = max(0, estimated_output)
    rep_in = max(0, reported.input_tokens)
    rep_out = max(0, reported.output_tokens)

    used_conservative = False
    final_in = rep_in
    final_out = rep_out

    if rep_in == 0 and est_in > 0:
        final_in = est_in
        used_conservative = True
    if rep_out == 0 and est_out > 0:
        final_out = est_out
        used_conservative = True

    return ReconciledUsage(
        input_tokens=final_in,
        output_tokens=final_out,
        estimated_input_tokens=est_in,
        estimated_output_tokens=est_out,
        source="estimated_conservative" if used_conservative else "reported",
    )


@dataclass(slots=True)
class _ScopeState:
    committed_tokens: int = 0
    reserved_tokens: int = 0
    tool_calls: int = 0
    active: dict[str, BudgetReservation] = field(default_factory=dict)


class QuotaLedger:
    """Async-safe quota ledger that prevents parallel overspending."""

    def __init__(self, config: QuotaConfig | None = None) -> None:
        self._config = config or QuotaConfig()
        self._lock = asyncio.Lock()
        self._scopes: dict[str, _ScopeState] = {}

    def _state(self, scope_key: str) -> _ScopeState:
        state = self._scopes.get(scope_key)
        if state is None:
            state = _ScopeState()
            self._scopes[scope_key] = state
        return state

    async def reserve(self, *, scope_key: str, tokens: int) -> BudgetReservation:
        """Atomically reserve *tokens* under *scope_key* or raise :class:`RuntimeLimitExceeded`."""
        requested = max(0, tokens)
        async with self._lock:
            state = self._state(scope_key)
            if (
                self._config.max_concurrent_reservations is not None
                and len(state.active) >= self._config.max_concurrent_reservations
            ):
                raise RuntimeLimitExceeded(
                    f"Concurrent reservation limit ({self._config.max_concurrent_reservations}) "
                    f"reached for scope {scope_key!r}."
                )
            projected = state.committed_tokens + state.reserved_tokens + requested
            if (
                self._config.max_total_tokens is not None
                and projected > self._config.max_total_tokens
            ):
                raise RuntimeLimitExceeded(
                    f"Aggregate token quota exceeded for scope {scope_key!r}: "
                    f"projected {projected} > limit {self._config.max_total_tokens}."
                )
            res = BudgetReservation(
                reservation_id=uuid.uuid4().hex[:12],
                scope_key=scope_key,
                reserved_tokens=requested,
            )
            state.reserved_tokens += requested
            state.active[res.reservation_id] = res
            return res

    async def commit(self, reservation: BudgetReservation, *, actual_tokens: int) -> None:
        """Settle *reservation* with *actual_tokens*, releasing unconsumed reserved budget."""
        actual = max(0, actual_tokens)
        async with self._lock:
            if reservation.committed or reservation.released:
                return
            state = self._state(reservation.scope_key)
            state.active.pop(reservation.reservation_id, None)
            state.reserved_tokens = max(0, state.reserved_tokens - reservation.reserved_tokens)
            state.committed_tokens += actual
            reservation.committed = True

    async def release(self, reservation: BudgetReservation) -> None:
        """Release an unused reservation (e.g. on cancellation or pre-send error)."""
        async with self._lock:
            if reservation.committed or reservation.released:
                return
            state = self._state(reservation.scope_key)
            state.active.pop(reservation.reservation_id, None)
            state.reserved_tokens = max(0, state.reserved_tokens - reservation.reserved_tokens)
            reservation.released = True

    async def record_tool_calls(self, *, scope_key: str, count: int) -> None:
        async with self._lock:
            state = self._state(scope_key)
            next_calls = state.tool_calls + max(0, count)
            if self._config.max_tool_calls is not None and next_calls > self._config.max_tool_calls:
                raise RuntimeLimitExceeded(
                    f"Aggregate tool call quota exceeded for scope {scope_key!r}: "
                    f"{next_calls} > {self._config.max_tool_calls}."
                )
            state.tool_calls = next_calls

    def snapshot(self, scope_key: str) -> QuotaSnapshot:
        state = self._scopes.get(scope_key) or _ScopeState()
        remaining: int | None = None
        if self._config.max_total_tokens is not None:
            remaining = max(
                0,
                self._config.max_total_tokens - (state.committed_tokens + state.reserved_tokens),
            )
        return QuotaSnapshot(
            scope_key=scope_key,
            committed_tokens=state.committed_tokens,
            reserved_tokens=state.reserved_tokens,
            remaining_tokens=remaining,
            active_reservations=len(state.active),
            tool_calls=state.tool_calls,
        )
