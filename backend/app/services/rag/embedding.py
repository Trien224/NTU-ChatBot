"""Embedding service utilizing Google GenAI SDK and gemini-embedding-001 (768D) with Smart Offline Fallback."""
import asyncio
import hashlib
import logging
import math
from typing import List, Optional
from google.genai import types
from app.core.config import settings
from app.core.key_manager import is_valid_gemini_key, key_manager

logger = logging.getLogger(__name__)

EXPECTED_DIMENSION: int = 768


def validate_vector_dimension(vector: Optional[List[float]], expected_dim: int = EXPECTED_DIMENSION) -> bool:
    """Validate whether an embedding vector has the expected dimension.

    Args:
        vector: Vector to check.
        expected_dim: Expected dimension length (default 768 for text-embedding-004).

    Returns:
        bool: True if vector is valid and matches expected dimension, False otherwise.
    """
    if vector is None or not isinstance(vector, (list, tuple)):
        return False
    return len(vector) == expected_dim


def ensure_dimension(vector: Optional[List[float]], expected_dim: int = EXPECTED_DIMENSION, fallback_seed: str = "empty") -> List[float]:
    """Ensure a vector has exactly expected_dim dimensions, padding or truncating if necessary.

    Args:
        vector: Vector embedding to normalize.
        expected_dim: Target dimension count.
        fallback_seed: Seed string for pseudo-vector generation if vector is invalid.

    Returns:
        List[float]: Exactly expected_dim elements.
    """
    if not vector or not isinstance(vector, (list, tuple)):
        return generate_pseudo_embedding(fallback_seed, dim=expected_dim)

    v_len = len(vector)
    if v_len == expected_dim:
        return list(vector)

    if v_len > expected_dim:
        logger.warning("Embedding dimension %d exceeds expected %d; truncating.", v_len, expected_dim)
        return list(vector[:expected_dim])

    # Pad with zeros if shorter
    logger.warning("Embedding dimension %d is shorter than expected %d; padding with zeros.", v_len, expected_dim)
    padded = list(vector) + [0.0] * (expected_dim - v_len)
    return padded


def generate_pseudo_embedding(text: str, dim: int = EXPECTED_DIMENSION) -> List[float]:
    """Generate a deterministic, normalized 768-dimensional unit pseudo-vector.

    Used as an offline fallback when Gemini API keys are placeholders or encounter errors.
    """
    clean = (text or "").strip()
    if not clean:
        clean = "empty_placeholder"

    values: List[float] = []
    for i in range(dim):
        h = hashlib.sha256(f"{clean}_{i}".encode("utf-8")).digest()
        seed_int = int.from_bytes(h[:4], byteorder="little")
        val = math.sin(seed_int * 0.0001)
        values.append(val)

    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [round(v / norm, 6) for v in values]


class EmbeddingService:
    """Generates vector embeddings with Google Gemini embedding model (768D) and dynamic key rotation."""

    def __init__(self, model: str = settings.EMBEDDING_MODEL, expected_dim: int = EXPECTED_DIMENSION) -> None:
        self.model = model or "gemini-embedding-001"
        self.expected_dim = expected_dim

    def _build_embed_config(self) -> types.EmbedContentConfig:
        """Build EmbedContentConfig enforcing 768 output dimensionality."""
        return types.EmbedContentConfig(output_dimensionality=self.expected_dim)

    async def get_embedding(self, text: str) -> List[float]:
        """Generate vector embedding for a single text string with validation and key rotation.

        Args:
            text: Text to be embedded.

        Returns:
            List[float]: 768-dimensional vector representation.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return generate_pseudo_embedding("empty", dim=self.expected_dim)

        # Fast check: If no valid Gemini keys ('AIza' / 'AQ.'), immediately skip (0ms) to pseudo-embedding
        valid_keys = getattr(key_manager, "valid_gemini_keys", [k for k in getattr(key_manager, "_keys", []) if is_valid_gemini_key(k)])
        if not valid_keys:
            return generate_pseudo_embedding(clean_text, dim=self.expected_dim)

        max_retries = max(len(valid_keys), 1)

        for attempt in range(max_retries):
            api_key = key_manager.get_next_key()
            if not is_valid_gemini_key(api_key):
                continue
            try:
                client = key_manager.get_client(api_key)
                response = await asyncio.wait_for(
                    client.aio.models.embed_content(
                        model=self.model,
                        contents=clean_text,
                        config=self._build_embed_config(),
                    ),
                    timeout=2.0,
                )
                if response.embeddings and len(response.embeddings) > 0:
                    embedding_values = response.embeddings[0].values
                    if embedding_values:
                        res_vec = list(embedding_values)
                        key_manager.mark_success(api_key)
                        return ensure_dimension(res_vec, expected_dim=self.expected_dim, fallback_seed=clean_text)
            except Exception as exc:
                key_manager.handle_api_error(api_key, exc)
                logger.warning(
                    "Embedding generation attempt %d failed with key ...%s (%s)",
                    attempt + 1,
                    api_key[-6:] if len(api_key) >= 6 else "***",
                    exc,
                )

        # Smart Offline Fallback: deterministic unit vector
        logger.info("Using Smart Offline Fallback for single embedding (Text: '%.40s...')", clean_text)
        return generate_pseudo_embedding(clean_text, dim=self.expected_dim)

    async def get_embeddings(self, texts: List[str], batch_size: int = 20) -> List[List[float]]:
        """Generate vector embeddings for a list of text strings in batches.

        Args:
            texts: List of strings to be embedded.
            batch_size: Number of texts per batch request.

        Returns:
            List[List[float]]: List of 768-dimensional vector embeddings corresponding to input texts.
        """
        if not texts:
            return []

        all_embeddings: List[List[float]] = []

        # Check if we should attempt Gemini API with valid Gemini keys ('AIza' / 'AQ.')
        valid_keys = getattr(key_manager, "valid_gemini_keys", [k for k in getattr(key_manager, "_keys", []) if is_valid_gemini_key(k)])

        if valid_keys:
            for i in range(0, len(texts), batch_size):
                batch = [(t or "").strip() for t in texts[i : i + batch_size]]
                max_retries = max(len(valid_keys), 1)
                batch_success = False

                for attempt in range(max_retries):
                    api_key = key_manager.get_next_key()
                    if not is_valid_gemini_key(api_key):
                        continue
                    try:
                        client = key_manager.get_client(api_key)
                        response = await asyncio.wait_for(
                            client.aio.models.embed_content(
                                model=self.model,
                                contents=batch,
                                config=self._build_embed_config(),
                            ),
                            timeout=3.0,
                        )
                        if response.embeddings and len(response.embeddings) == len(batch):
                            for idx_in_batch, emb in enumerate(response.embeddings):
                                seed = batch[idx_in_batch] if idx_in_batch < len(batch) else "empty"
                                if emb.values:
                                    vec = ensure_dimension(list(emb.values), expected_dim=self.expected_dim, fallback_seed=seed)
                                    all_embeddings.append(vec)
                                else:
                                    all_embeddings.append(generate_pseudo_embedding(seed, dim=self.expected_dim))
                            key_manager.mark_success(api_key)
                            batch_success = True
                            break
                    except Exception as exc:
                        key_manager.handle_api_error(api_key, exc)
                        logger.warning(
                            "Batch embedding attempt %d failed with key ...%s (%s)",
                            attempt + 1,
                            api_key[-6:] if len(api_key) >= 6 else "***",
                            exc,
                        )

                if not batch_success:
                    # Smart Offline Fallback for this batch
                    for single_text in batch:
                        all_embeddings.append(generate_pseudo_embedding(single_text, dim=self.expected_dim))
        else:
            # Direct Smart Offline Fallback (0ms wait)
            logger.info("Generating %d pseudo-embeddings via Smart Offline Fallback (0 valid Gemini keys)", len(texts))
            for single_text in texts:
                all_embeddings.append(generate_pseudo_embedding(single_text, dim=self.expected_dim))

        return all_embeddings


# Global singleton instance
embedding_service = EmbeddingService()


async def get_embedding(text: str) -> List[float]:
    """Convenience helper to get vector embedding for single text."""
    return await embedding_service.get_embedding(text)


async def get_embeddings(texts: List[str]) -> List[List[float]]:
    """Convenience helper to get vector embeddings for multiple texts."""
    return await embedding_service.get_embeddings(texts)
