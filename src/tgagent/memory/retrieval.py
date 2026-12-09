"""Scope-first hybrid lexical/semantic RAG retriever with lexical fallback."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import structlog

from tgagent.memory.embeddings import (
    EmbeddingProvider,
    compute_fact_content_hash,
    cosine_similarity,
    tokenize_text,
)
from tgagent.storage.base import MemoryRepository
from tgagent.storage.models import MemoryEmbedding, MemoryFact, MemoryScope

if TYPE_CHECKING:
    from tgagent.security.consent import ConsentStore

log = structlog.get_logger(__name__)

_MAX_TOP_K = 20


@dataclass(slots=True, frozen=True)
class RetrievedFact:
    """A permitted memory fact with retrieval score breakdown."""

    fact: MemoryFact
    score: float
    lexical_score: float
    semantic_score: float


def lexical_relevance(query: str, fact: MemoryFact) -> float:
    """Compute a normalized [0.0, 1.0] lexical relevance score for a fact."""
    q_norm = query.strip().lower()
    if not q_norm:
        return 0.0
    doc_text = f"{fact.key} {fact.value}".lower()
    if q_norm in doc_text:
        return 1.0
    q_tokens = set(tokenize_text(q_norm))
    if not q_tokens:
        return 0.0
    doc_tokens = set(tokenize_text(doc_text))
    overlap = len(q_tokens & doc_tokens)
    return overlap / len(q_tokens)


class MemoryRetriever:
    """Hybrid lexical/semantic retriever enforcing scope/consent/TTL pre-filtering.

    Pre-filters strictly before any embedding sync or ranking so quarantined,
    expired, cross-scope, or consent-revoked records never enter retrieval.
    """

    def __init__(
        self,
        memory: MemoryRepository,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        default_top_k: int = 5,
        lexical_weight: float = 0.35,
        semantic_weight: float = 0.65,
    ) -> None:
        self._memory = memory
        self._provider = embedding_provider
        self._default_top_k = max(1, min(default_top_k, _MAX_TOP_K))
        self._lexical_weight = lexical_weight
        self._semantic_weight = semantic_weight

    async def sync_scope_embeddings(
        self,
        *,
        scope: MemoryScope,
        facts: list[MemoryFact] | None = None,
        consent_store: ConsentStore | None = None,
        now: datetime | None = None,
    ) -> int:
        """Refresh missing or stale embeddings for permitted facts in ``scope``."""
        if self._provider is None:
            return 0
        permitted = (
            facts
            if facts is not None
            else await self._memory.list_all(
                scope=scope,
                limit=500,
                now=now,
                consent_store=consent_store,
            )
        )
        if not permitted:
            return 0
        existing = await self._memory.get_embeddings_for_scope(
            scope,
            embedding_version=self._provider.embedding_version,
        )
        stale: list[tuple[MemoryFact, str]] = []
        for fact in permitted:
            content_hash = compute_fact_content_hash(fact)
            current = existing.get(fact.id)
            if (
                current is None
                or current.embedding_version != self._provider.embedding_version
                or current.content_hash != content_hash
            ):
                stale.append((fact, content_hash))
        if not stale:
            return 0
        texts = [f"{fact.key}: {fact.value}" for fact, _ in stale]
        vectors = await self._provider.embed(texts)
        for (fact, content_hash), vec in zip(stale, vectors, strict=True):
            await self._memory.upsert_embedding(
                MemoryEmbedding(
                    fact_id=fact.id,
                    scope_key=scope.scope_key,
                    embedding_version=self._provider.embedding_version,
                    content_hash=content_hash,
                    dimensions=len(vec),
                    vector=list(vec),
                )
            )
        return len(stale)

    async def retrieve(
        self,
        query: str,
        *,
        scope: MemoryScope,
        top_k: int | None = None,
        consent_store: ConsentStore | None = None,
        now: datetime | None = None,
    ) -> list[RetrievedFact]:
        """Retrieve bounded top-k permitted facts in ``scope`` for ``query``."""
        bounded_k = max(
            1,
            min(top_k if top_k is not None else self._default_top_k, _MAX_TOP_K),
        )
        # Pre-filter strictly before embedding sync or scoring.
        permitted = await self._memory.list_all(
            scope=scope,
            limit=500,
            now=now,
            consent_store=consent_store,
        )
        if not permitted:
            return []

        semantic_scores: dict[str, float] = {}
        use_semantic = False
        if self._provider is not None and query.strip():
            try:
                await self.sync_scope_embeddings(
                    scope=scope,
                    facts=permitted,
                    consent_store=consent_store,
                    now=now,
                )
                query_vec = (await self._provider.embed([query]))[0]
                stored = await self._memory.get_embeddings_for_scope(
                    scope,
                    embedding_version=self._provider.embedding_version,
                )
                for fact in permitted:
                    emb = stored.get(fact.id)
                    if emb is not None:
                        sim = cosine_similarity(query_vec, emb.vector)
                        semantic_scores[fact.id] = max(0.0, sim)
                use_semantic = True
            except Exception as exc:  # noqa: BLE001 - intentional lexical fallback on provider failure
                log.warning(
                    "memory.embedding_fallback_to_lexical",
                    error=str(exc),
                    scope_key=scope.scope_key,
                )
                use_semantic = False

        scored: list[RetrievedFact] = []
        for fact in permitted:
            lex = lexical_relevance(query, fact)
            if use_semantic:
                sem = semantic_scores.get(fact.id, 0.0)
                total = self._lexical_weight * lex + self._semantic_weight * sem
            else:
                sem = 0.0
                total = lex
                if total <= 0.0:
                    continue
            scored.append(
                RetrievedFact(
                    fact=fact,
                    score=total,
                    lexical_score=lex,
                    semantic_score=sem,
                )
            )
        scored.sort(
            key=lambda item: (item.score, item.fact.updated_at),
            reverse=True,
        )
        return scored[:bounded_k]
