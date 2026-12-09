"""Controlled provenance-linked scope summarization (reference R03)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from tgagent.llm.base import GenerationParams, LLMProvider, Message
from tgagent.storage.base import MemoryRepository
from tgagent.storage.models import MemoryFact, MemoryScope, MemorySummary, SummaryStatus

if TYPE_CHECKING:
    from tgagent.security.consent import ConsentStore

_SUMMARY_SYSTEM_PROMPT = (
    "You summarize strictly the provided permitted memory records for a single "
    "scope. Do not invent facts, claim unseen history, or imitate any person. "
    "Output a concise factual summary."
)


def _format_facts_for_summary(facts: list[MemoryFact]) -> str:
    lines = [
        f"- [{fact.id}] ({fact.kind.value}/{fact.category}) {fact.key}: {fact.value}"
        for fact in facts
    ]
    return "Permitted memory records:\n" + "\n".join(lines)


class MemorySummarizer:
    """Owner-controlled summarization of permitted records with provenance (R03)."""

    def __init__(
        self,
        memory: MemoryRepository,
        llm: LLMProvider,
        *,
        max_source_facts: int = 50,
    ) -> None:
        self._memory = memory
        self._llm = llm
        self._max_source_facts = max(1, min(max_source_facts, 200))

    async def summarize_scope(
        self,
        *,
        scope: MemoryScope,
        consent_store: ConsentStore | None = None,
        now: datetime | None = None,
        max_facts: int | None = None,
        instruction: str = "",
    ) -> MemorySummary:
        """Summarize permitted records in ``scope`` and record provenance."""
        limit = min(
            max_facts if max_facts is not None else self._max_source_facts,
            self._max_source_facts,
        )
        permitted = await self._memory.list_all(
            scope=scope,
            limit=limit,
            now=now,
            consent_store=consent_store,
        )
        if not permitted:
            raise ValueError("No permitted memory records available to summarize")

        user_prompt = _format_facts_for_summary(permitted)
        if instruction.strip():
            user_prompt = f"{instruction.strip()}\n\n{user_prompt}"

        completion = await self._llm.complete(
            system=_SUMMARY_SYSTEM_PROMPT,
            messages=[Message.user(user_prompt)],
            params=GenerationParams(max_output_tokens=512),
        )
        summary_text = completion.text.strip()
        if not summary_text:
            raise RuntimeError("LLM returned empty summary")

        consent_refs = sorted({fact.consent_ref for fact in permitted if fact.consent_ref})
        summary = MemorySummary(
            scope_key=scope.scope_key,
            profile_id=scope.profile_id,
            account_id=scope.account_id,
            chat_id=scope.chat_id,
            participant_id=scope.participant_id,
            summary_text=summary_text,
            source_fact_ids=[fact.id for fact in permitted],
            source_consent_refs=consent_refs,
            status=SummaryStatus.ACTIVE,
            invalidation_reason=None,
        )
        return await self._memory.put_summary(summary)

    async def inspect_summary(
        self,
        scope: MemoryScope,
        *,
        include_invalidated: bool = True,
    ) -> MemorySummary | None:
        """Inspect the stored summary and provenance for ``scope``."""
        return await self._memory.get_summary(scope, include_invalidated=include_invalidated)

    async def reset_summary(
        self,
        scope: MemoryScope,
        *,
        reason: str = "owner_reset",
    ) -> bool:
        """Reset/clear the stored summary for ``scope``."""
        return await self._memory.reset_summary(scope, reason=reason)

    async def invalidate_on_revocation(
        self,
        *,
        scope: MemoryScope | None = None,
        consent_ref: str | None = None,
        fact_id: str | None = None,
        reason: str = "source_revoked",
    ) -> int:
        """Invalidate any active summaries linked to revoked sources or consent."""
        return await self._memory.invalidate_summaries(
            scope=scope,
            consent_ref=consent_ref,
            fact_id=fact_id,
            reason=reason,
        )
