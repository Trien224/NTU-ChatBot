"""RAG retrieval, embedding, reranking, and pipeline orchestration package."""
from typing import Any

from app.services.rag.embedding import (
    EmbeddingService,
    embedding_service,
    get_embedding,
    get_embeddings,
)
from app.services.rag.reranker import (
    LocalHybridReranker,
    local_reranker,
    rerank_chunks,
)

__all__ = [
    "EmbeddingService",
    "embedding_service",
    "get_embedding",
    "get_embeddings",
    "LocalHybridReranker",
    "local_reranker",
    "rerank_chunks",
    "RAGPipeline",
    "rag_pipeline",
]

_LAZY_PIPELINE_EXPORTS = frozenset({"RAGPipeline", "rag_pipeline"})


def __getattr__(name: str) -> Any:
    """Lazily expose RAGPipeline symbols to break circular imports with app.services.llm."""
    if name in _LAZY_PIPELINE_EXPORTS:
        from app.services.rag import rag_pipeline as _rag_pipeline_mod

        return getattr(_rag_pipeline_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
