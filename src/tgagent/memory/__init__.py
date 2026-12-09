"""Semantic memory, hybrid RAG retrieval, and controlled summarization."""

from tgagent.memory.embeddings import (
    DeterministicFakeEmbeddingProvider,
    EmbeddingProvider,
    compute_fact_content_hash,
    cosine_similarity,
)
from tgagent.memory.retrieval import MemoryRetriever, RetrievedFact, lexical_relevance
from tgagent.memory.summarizer import MemorySummarizer

__all__ = [
    "DeterministicFakeEmbeddingProvider",
    "EmbeddingProvider",
    "MemoryRetriever",
    "MemorySummarizer",
    "RetrievedFact",
    "compute_fact_content_hash",
    "cosine_similarity",
    "lexical_relevance",
]
