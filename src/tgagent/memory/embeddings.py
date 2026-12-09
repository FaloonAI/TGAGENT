"""Embedding provider protocol, pure-Python similarity, and deterministic fake provider."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from tgagent.storage.models import MemoryFact

_TOKEN_RE = re.compile(r"[a-z0-9\u0430-\u044f\u0451_]+", re.IGNORECASE)


def tokenize_text(text: str) -> list[str]:
    """Extract lowercase alphanumeric tokens (Latin and Cyrillic)."""
    return [tok.lower() for tok in _TOKEN_RE.findall(text)]


def compute_fact_content_hash(fact: MemoryFact) -> str:
    """Return a deterministic SHA-256 digest of a fact's indexable fields."""
    payload = f"{fact.key}\n{fact.value}\n{fact.category}\n{fact.kind.value}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_vector(values: Sequence[float]) -> list[float]:
    """L2-normalize a vector; returns zeros if norm is zero."""
    norm = math.sqrt(sum(v * v for v in values))
    if norm <= 0.0:
        return [0.0 for _ in values]
    return [v / norm for v in values]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity in ``[-1.0, 1.0]`` (0.0 for empty or mismatched vectors)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Provider-neutral text embedding interface."""

    @property
    def model_id(self) -> str: ...

    @property
    def embedding_version(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class DeterministicFakeEmbeddingProvider:
    """Offline deterministic embedding provider with optional semantic concept mapping.

    Maps each token (and any configured synonym/concept group it belongs to) onto
    deterministic hashed coordinates in ``R^dimensions`` and L2-normalizes the
    result. Used for offline tests and reproducible synthetic RAG benchmarks.
    """

    def __init__(
        self,
        *,
        dimensions: int = 64,
        embedding_version: str = "fake-v1",
        model_id: str = "deterministic-fake",
        synonym_groups: Sequence[Sequence[str]] = (),
        raise_on_embed: bool = False,
    ) -> None:
        if dimensions < 8:
            raise ValueError("dimensions must be >= 8")
        self._dimensions = dimensions
        self._embedding_version = embedding_version
        self._model_id = model_id
        self.raise_on_embed = raise_on_embed
        self.call_count = 0
        self._token_to_concept: dict[str, str] = {}
        for idx, group in enumerate(synonym_groups):
            concept = f"__concept_{idx}__"
            for term in group:
                for tok in tokenize_text(term):
                    self._token_to_concept[tok] = concept

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def embedding_version(self) -> str:
        return self._embedding_version

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.raise_on_embed:
            raise RuntimeError("fake embedding provider failure")
        self.call_count += 1
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        for tok in tokenize_text(text):
            concept = self._token_to_concept.get(tok)
            if concept is not None:
                self._add_feature(vec, concept, weight=2.0)
            self._add_feature(vec, f"tok:{tok}", weight=0.5)
        return normalize_vector(vec)

    def _add_feature(self, vec: list[float], feature: str, *, weight: float) -> None:
        digest = hashlib.blake2b(
            f"{self._embedding_version}:{feature}".encode(),
            digest_size=8,
        ).digest()
        idx = int.from_bytes(digest[:4], "big") % self._dimensions
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight
