"""TDD tests for B09 Semantic memory, hybrid RAG benchmark, and R03 summarization."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tgagent.config.settings import Settings
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.llm.base import Completion, LLMProvider, Message
from tgagent.memory.embeddings import DeterministicFakeEmbeddingProvider
from tgagent.memory.retrieval import MemoryRetriever
from tgagent.memory.summarizer import MemorySummarizer
from tgagent.risk import TrustLevel
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.security.permissions import PermissionEngine
from tgagent.security.revocation import RevocationManager
from tgagent.storage.models import MemoryFact, MemoryScope, SummaryStatus
from tgagent.storage.sqlite import SQLiteStorage
from tgagent.tools.base import ToolContext
from tgagent.tools.memory_tools import MemoryReadTool


class _FakeSummaryLLM:
    """Minimal offline LLMProvider for R03 summarization tests."""

    def __init__(self, reply: str = "Summary: Alice prefers morning coffee.") -> None:
        self.reply = reply
        self.calls: list[list[Message]] = []

    async def complete(
        self,
        *,
        system: object,
        messages: list[Message],
        tools: object = (),
        params: object = None,
    ) -> Completion:
        del system, tools, params
        self.calls.append(messages)
        return Completion(message=Message.assistant(self.reply))


def _assert_llm_protocol(provider: LLMProvider) -> None:
    assert hasattr(provider, "complete")


SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("coffee", "espresso", "caffeine", "beverage", "drink"),
    ("flight", "airline", "aviation", "travel", "boarding"),
    ("salary", "compensation", "payroll", "remuneration", "paycheck"),
    ("allergy", "allergic", "intolerance", "anaphylaxis", "peanuts"),
    ("timezone", "utc", "clock", "offset", "berlin"),
    ("language", "locale", "russian", "cyrillic", "fluent"),
    ("deadline", "cutoff", "milestone", "due", "friday"),
    ("laptop", "hardware", "workstation", "thinkpad", "machine"),
    ("doctor", "physician", "clinic", "medical", "appointment"),
    ("bicycle", "cycling", "commute", "bike", "pedal"),
)


BENCHMARK_CORPUS: tuple[tuple[str, str, str], ...] = (
    ("f01", "morning_beverage", "Drinks double espresso every morning"),
    ("f02", "air_carrier", "Books window seats for domestic travel"),
    ("f03", "pay_schedule", "Monthly remuneration arrives on the fifth"),
    ("f04", "dietary_risk", "Severe intolerance to roasted peanuts"),
    ("f05", "time_offset", "Works from Berlin on UTC+1 clock"),
    ("f06", "spoken_tongue", "Fluent in Russian and technical English"),
    ("f07", "release_cutoff", "Production milestone is due next Friday"),
    ("f08", "dev_hardware", "Primary workstation is a Linux ThinkPad"),
    ("f09", "health_visit", "Quarterly clinic checkup with family physician"),
    ("f10", "daily_transit", "Uses a road bicycle for office commute"),
    ("f11", "tea_note", "Keeps herbal chamomile in the pantry"),
    ("f12", "hotel_chain", "Prefers quiet rooms away from elevators"),
    ("f13", "tax_id", "Files annual declarations in March"),
    ("f14", "gym_routine", "Swims three laps on Tuesday evenings"),
    ("f15", "pet_name", "Adopted a grey tabby cat named Misha"),
    ("f16", "music_taste", "Listens to ambient cello while coding"),
    ("f17", "reading_list", "Collects vintage sci-fi paperbacks"),
    ("f18", "backup_drive", "Stores encrypted archives on cold SSD"),
    ("f19", "parking_spot", "Leaves sedan in underground bay B4"),
    ("f20", "plant_care", "Waters balcony succulents once weekly"),
)


BENCHMARK_QUERIES: tuple[tuple[str, set[str]], ...] = (
    ("caffeine coffee drink", {"f01"}),
    ("airline flight boarding", {"f02"}),
    ("salary paycheck compensation", {"f03"}),
    ("allergy allergic anaphylaxis", {"f04"}),
    ("timezone utc offset", {"f05"}),
    ("language locale cyrillic", {"f06"}),
    ("deadline cutoff", {"f07"}),
    ("laptop machine", {"f08"}),
    ("doctor medical appointment", {"f09"}),
    ("cycling bike pedal", {"f10"}),
)


def _recall_at_k(results_per_query: list[list[str]], expected: list[set[str]], k: int) -> float:
    hits = 0
    for ranked_ids, exp in zip(results_per_query, expected, strict=True):
        if exp & set(ranked_ids[:k]):
            hits += 1
    return hits / len(expected)


@pytest.mark.asyncio
async def test_synthetic_rag_benchmark_beats_lexical_baseline(tmp_path: Path) -> None:
    """Fixed synthetic benchmark meets agreed Recall@3 >= 0.90 and Recall@5 == 1.00."""
    store = SQLiteStorage(tmp_path / "rag_bench.db")
    await store.connect()
    try:
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="100")
        other_scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="999")
        for fact_id, key, value in BENCHMARK_CORPUS:
            await store.memory.put(
                MemoryFact(
                    id=fact_id,
                    key=key,
                    value=value,
                    scope_key=scope.scope_key,
                    profile_id=scope.profile_id,
                    account_id=scope.account_id,
                    chat_id=scope.chat_id,
                )
            )
        # Distractor with exact lexical keyword in a DIFFERENT scope must never leak.
        await store.memory.put(
            MemoryFact(
                id="leak_other",
                key="caffeine_leak",
                value="caffeine coffee drink espresso",
                scope_key=other_scope.scope_key,
                profile_id=other_scope.profile_id,
                account_id=other_scope.account_id,
                chat_id=other_scope.chat_id,
            )
        )

        lexical_only = MemoryRetriever(store.memory, embedding_provider=None)
        provider = DeterministicFakeEmbeddingProvider(
            dimensions=64,
            embedding_version="bench-v1",
            synonym_groups=SYNONYM_GROUPS,
        )
        hybrid = MemoryRetriever(
            store.memory,
            embedding_provider=provider,
            lexical_weight=0.25,
            semantic_weight=0.75,
        )

        expected = [exp for _, exp in BENCHMARK_QUERIES]
        lex_ids: list[list[str]] = []
        hyb_ids: list[list[str]] = []
        for query, _ in BENCHMARK_QUERIES:
            lex_res = await lexical_only.retrieve(query, scope=scope, top_k=5)
            hyb_res = await hybrid.retrieve(query, scope=scope, top_k=5)
            lex_ids.append([r.fact.id for r in lex_res])
            hyb_ids.append([r.fact.id for r in hyb_res])
            assert "leak_other" not in hyb_ids[-1]

        lex_r3 = _recall_at_k(lex_ids, expected, 3)
        hyb_r3 = _recall_at_k(hyb_ids, expected, 3)
        hyb_r5 = _recall_at_k(hyb_ids, expected, 5)

        assert lex_r3 <= 0.40
        assert hyb_r3 >= 0.90
        assert hyb_r5 == 1.00
        assert (hyb_r3 - lex_r3) >= 0.50
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_lexical_fallback_when_provider_missing_or_failing(tmp_path: Path) -> None:
    store = SQLiteStorage(tmp_path / "fallback.db")
    await store.connect()
    try:
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="200")
        await store.memory.put(
            MemoryFact(
                id="fact_tea",
                key="evening_tea",
                value="Drinks green oolong tea",
                scope_key=scope.scope_key,
                profile_id=scope.profile_id,
                account_id=scope.account_id,
                chat_id=scope.chat_id,
            )
        )
        failing_provider = DeterministicFakeEmbeddingProvider(raise_on_embed=True)
        retriever = MemoryRetriever(store.memory, embedding_provider=failing_provider)

        results = await retriever.retrieve("oolong tea", scope=scope, top_k=5)
        assert [r.fact.id for r in results] == ["fact_tea"]
        assert results[0].semantic_score == 0.0
        assert results[0].lexical_score > 0.0
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_stale_index_refresh_on_content_change_and_version_bump(tmp_path: Path) -> None:
    store = SQLiteStorage(tmp_path / "stale.db")
    await store.connect()
    try:
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="300")
        fact = MemoryFact(
            id="fact_1",
            key="city",
            value="Lives in Berlin",
            scope_key=scope.scope_key,
            profile_id=scope.profile_id,
            account_id=scope.account_id,
            chat_id=scope.chat_id,
        )
        await store.memory.put(fact)

        p1 = DeterministicFakeEmbeddingProvider(
            embedding_version="v1", synonym_groups=SYNONYM_GROUPS
        )
        r1 = MemoryRetriever(store.memory, embedding_provider=p1)
        synced_first = await r1.sync_scope_embeddings(scope=scope)
        assert synced_first == 1
        # Second sync with unchanged content/version is a no-op (0 re-embeds).
        assert await r1.sync_scope_embeddings(scope=scope) == 0

        # Editing the fact's value invalidates content_hash -> re-indexed.
        fact.value = "Moved to Munich"
        await store.memory.put(fact)
        assert await r1.sync_scope_embeddings(scope=scope) == 1

        # Bumping embedding_version triggers re-indexing for the new version.
        p2 = DeterministicFakeEmbeddingProvider(
            embedding_version="v2", synonym_groups=SYNONYM_GROUPS
        )
        r2 = MemoryRetriever(store.memory, embedding_provider=p2)
        assert await r2.sync_scope_embeddings(scope=scope) == 1
        v2_map = await store.memory.get_embeddings_for_scope(scope, embedding_version="v2")
        assert "fact_1" in v2_map
        assert v2_map["fact_1"].embedding_version == "v2"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_pre_filtering_scope_ttl_consent_and_cascade_delete(tmp_path: Path) -> None:
    store = SQLiteStorage(tmp_path / "isolation.db")
    await store.connect()
    try:
        now = datetime.now(UTC)
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="400")
        consent_store = InMemoryConsentStore()
        valid_consent = ConsentRecord(
            consent_id="c_valid",
            subject="",
            purposes=frozenset({"memory"}),
            scope=Scope(profile_id="p1", account_id="acc1", chat_id="400"),
            granted_at=now - timedelta(hours=1),
        )
        revoked_consent = ConsentRecord(
            consent_id="c_revoked",
            subject="",
            purposes=frozenset({"memory"}),
            scope=Scope(profile_id="p1", account_id="acc1", chat_id="400"),
            granted_at=now - timedelta(hours=2),
            revoked_at=now - timedelta(minutes=5),
        )
        consent_store.grant(valid_consent)
        consent_store.grant(revoked_consent)

        await store.memory.put(
            MemoryFact(
                id="ok_fact",
                key="coffee_ok",
                value="Espresso allowed",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="400",
                consent_ref="c_valid",
            )
        )
        await store.memory.put(
            MemoryFact(
                id="revoked_fact",
                key="coffee_revoked",
                value="Espresso revoked",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="400",
                consent_ref="c_revoked",
            )
        )
        await store.memory.put(
            MemoryFact(
                id="expired_fact",
                key="coffee_expired",
                value="Espresso expired",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="400",
                consent_ref="c_valid",
                expires_at=now - timedelta(seconds=1),
            )
        )
        await store.memory.put(
            MemoryFact(
                id="quarantined_fact",
                key="coffee_quarantined",
                value="Espresso quarantined",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="400",
                consent_ref="c_valid",
                quarantined=True,
            )
        )

        provider = DeterministicFakeEmbeddingProvider(synonym_groups=SYNONYM_GROUPS)
        retriever = MemoryRetriever(store.memory, embedding_provider=provider)
        res = await retriever.retrieve(
            "espresso",
            scope=scope,
            consent_store=consent_store,
            now=now,
        )
        assert [r.fact.id for r in res] == ["ok_fact"]

        # Only ok_fact was embedded; revoked/expired/quarantined were filtered BEFORE embedding.
        embs = await store.memory.get_embeddings_for_scope(scope)
        assert list(embs.keys()) == ["ok_fact"]

        # Deleting fact cascades to its embedding; purge_chat cleans remaining rows.
        assert await store.memory.delete("coffee_ok", scope=scope) is True
        assert await store.memory.get_embeddings_for_scope(scope) == {}

        purged = await store.purge_chat(400)
        assert purged["memory"] >= 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_r03_controlled_summarization_inspect_reset_and_revocation(tmp_path: Path) -> None:
    store = SQLiteStorage(tmp_path / "r03.db")
    await store.connect()
    try:
        now = datetime.now(UTC)
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="500")
        consent_store = InMemoryConsentStore()
        consent_store.grant(
            ConsentRecord(
                consent_id="c_500",
                subject="",
                purposes=frozenset({"memory"}),
                scope=Scope(profile_id="p1", account_id="acc1", chat_id="500"),
                granted_at=now - timedelta(hours=1),
            )
        )
        await store.memory.put(
            MemoryFact(
                id="src_1",
                key="coffee",
                value="Prefers black espresso",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="500",
                consent_ref="c_500",
            )
        )

        fake_llm = _FakeSummaryLLM("User prefers black espresso.")
        _assert_llm_protocol(fake_llm)
        summarizer = MemorySummarizer(store.memory, fake_llm)

        summary = await summarizer.summarize_scope(
            scope=scope,
            consent_store=consent_store,
            now=now,
        )
        assert summary.status == SummaryStatus.ACTIVE
        assert summary.source_fact_ids == ["src_1"]
        assert summary.source_consent_refs == ["c_500"]

        # RuntimeAdmin inspect & reset in Russian
        settings = Settings()
        admin = RuntimeAdmin(settings, PermissionEngine(settings.permissions), memory=store.memory)
        inspected = await admin.inspect_memory_summary(scope)
        assert "src_1" in inspected.message
        assert "c_500" in inspected.message
        assert "active" in inspected.message

        # RevocationManager invalidates active summary when source consent is revoked
        revoker = RevocationManager(consent_store=consent_store, memory=store.memory)
        rev_res = await revoker.revoke("c_500", reason="owner_revoked_consent")
        assert rev_res.consent_revoked is True
        assert rev_res.summaries_invalidated == 1
        assert await store.memory.get_summary(scope, include_invalidated=False) is None
        inv = await store.memory.get_summary(scope, include_invalidated=True)
        assert inv is not None
        assert inv.status == SummaryStatus.INVALIDATED
        assert inv.invalidation_reason == "owner_revoked_consent"

        # Owner reset clears summary text & provenance
        reset_res = await admin.reset_memory_summary(scope)
        assert "сброшена" in reset_res.message.lower()
        after_reset = await store.memory.get_summary(scope, include_invalidated=True)
        assert after_reset is not None
        assert after_reset.status == SummaryStatus.RESET
        assert after_reset.source_fact_ids == []
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_memory_read_tool_uses_hybrid_retriever(tmp_path: Path) -> None:
    store = SQLiteStorage(tmp_path / "tool.db")
    await store.connect()
    try:
        scope = MemoryScope(profile_id="p1", account_id="acc1", chat_id="600")
        await store.memory.put(
            MemoryFact(
                id="f_tool",
                key="morning_drink",
                value="Drinks double espresso",
                scope_key=scope.scope_key,
                profile_id="p1",
                account_id="acc1",
                chat_id="600",
            )
        )
        provider = DeterministicFakeEmbeddingProvider(synonym_groups=SYNONYM_GROUPS)
        ctx = ToolContext(
            run_id="run-1",
            settings=Settings(),
            memory=store.memory,
            scope=scope,
            embedding_provider=provider,
        )
        res = await MemoryReadTool().run({"query": "caffeine beverage", "limit": 3}, ctx)
        assert res.trust == TrustLevel.UNTRUSTED
        body = json.loads(res.content)
        assert body["count"] == 1
        assert body["facts"][0]["key"] == "morning_drink"
    finally:
        await store.close()
