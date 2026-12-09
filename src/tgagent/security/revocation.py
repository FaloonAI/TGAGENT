"""Consent revocation cascading to caches, scheduled tasks, and chat watches."""

from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

from tgagent.security.consent import ConsentStore


@dataclass(slots=True, frozen=True)
class RevocationResult:
    """Summary of state invalidated when a consent record is revoked."""

    consent_revoked: bool
    tasks_disabled: int = 0
    watches_disabled: int = 0
    caches_cleared: int = 0
    summaries_invalidated: int = 0


class RevocationManager:
    """Coordinates consent revocation across caches, scheduled jobs, and watches."""

    def __init__(
        self,
        *,
        consent_store: ConsentStore,
        tasks: Any = None,
        watches: Any = None,
        memory: Any = None,
    ) -> None:
        self._consent_store = consent_store
        self._tasks = tasks
        self._watches = watches
        self._memory = memory
        self._caches: dict[str, MutableMapping[Any, Any]] = {}

    def register_cache(self, name: str, cache: MutableMapping[Any, Any]) -> None:
        """Register an in-memory cache to invalidate when consent is revoked."""
        self._caches[name] = cache

    async def revoke(self, consent_id: str, *, reason: str = "consent_revoked") -> RevocationResult:
        """Revoke *consent_id* and invalidate matching caches, tasks, and watches."""
        record = self._consent_store.get(consent_id)
        revoked = self._consent_store.revoke(consent_id)
        if not revoked or record is None:
            return RevocationResult(consent_revoked=False)

        caches_cleared = 0
        for cache in self._caches.values():
            if cache:
                cache.clear()
                caches_cleared += 1

        target_chat = record.scope.chat_id
        tasks_disabled = 0
        if self._tasks is not None:
            tasks = await self._tasks.list_all(enabled_only=True)
            for task in tasks:
                task_chat = task.metadata.get("chat_id")
                if target_chat is None or (
                    task_chat is not None and str(task_chat).strip() == str(target_chat).strip()
                ):
                    task.enabled = False
                    await self._tasks.update(task)
                    tasks_disabled += 1

        watches_disabled = 0
        if self._watches is not None:
            watches = await self._watches.list_all(enabled_only=True)
            for watch in watches:
                if target_chat is None or str(watch.chat_id) == str(target_chat).strip():
                    watch.enabled = False
                    watch.stopped_because = reason
                    await self._watches.update(watch)
                    watches_disabled += 1

        summaries_invalidated = 0
        if self._memory is not None:
            summaries_invalidated = await self._memory.invalidate_summaries(
                consent_ref=consent_id,
                reason=reason,
            )

        return RevocationResult(
            consent_revoked=True,
            tasks_disabled=tasks_disabled,
            watches_disabled=watches_disabled,
            caches_cleared=caches_cleared,
            summaries_invalidated=summaries_invalidated,
        )
