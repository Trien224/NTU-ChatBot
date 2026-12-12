"""Qdrant vector repository implementing dual-write search with MongoDB as Source of Truth."""
import asyncio
from datetime import date, datetime
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid
import weakref

from qdrant_client import AsyncQdrantClient, models

from app.core.config import settings
from app.db.repositories.vector_repo import VectorRepository

logger = logging.getLogger(__name__)

_SYSTEM_MARKER_CHUNK_ID = "__init_system_marker__"
_SYSTEM_MARKER_FILENAME = "init_system.txt"


def make_point_id(collection_name: str, chunk_id: str) -> str:
    """Return a deterministic UUIDv5 Qdrant point ID for idempotent upserts."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"ntu-edubot:{collection_name}:{chunk_id}"))


def _to_json_safe(value: Any) -> Any:
    """Recursively normalize Python objects (datetime, Path, etc.) into JSON-safe primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_json_safe(item) for item in value]
    return str(value)


def _is_system_marker(chunk: Dict[str, Any]) -> bool:
    """Return True if chunk is an internal initialization marker that must not be indexed."""
    chunk_id = str(chunk.get("chunk_id") or "").strip()
    meta = chunk.get("metadata") if isinstance(chunk.get("metadata"), dict) else {}
    filename = str(meta.get("filename") or "").strip()
    return chunk_id == _SYSTEM_MARKER_CHUNK_ID or filename == _SYSTEM_MARKER_FILENAME


def _build_payload(chunk: Dict[str, Any], is_student: bool) -> Dict[str, Any]:
    """Build a JSON-safe Qdrant payload without MongoDB _id or embedding vector."""
    raw_copy = {k: v for k, v in chunk.items() if k not in {"_id", "embedding"}}
    payload = _to_json_safe(raw_copy)
    if not isinstance(payload, dict):
        payload = {}

    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        meta = {}

    if is_student:
        meta["scope"] = "student"
    else:
        meta["scope"] = "official"
        if not str(meta.get("category") or "").strip():
            meta["category"] = "rules"
        if meta.get("student_id") in (None, ""):
            meta.pop("student_id", None)

    payload["metadata"] = meta
    payload["chunk_id"] = str(payload.get("chunk_id") or "")
    payload["text"] = str(payload.get("text") or "")
    return payload


class QdrantVectorRepository(VectorRepository):
    """Dual-write vector repository backed by Qdrant with MongoDB Source of Truth and fail-open fallback."""

    make_point_id = staticmethod(make_point_id)

    def __init__(self, client_factory: Optional[Callable[[], Any]] = None) -> None:
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._loop_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = (
            weakref.WeakKeyDictionary()
        )
        self._ensured_collections: set[str] = set()
        self._unhealthy_until: float = 0.0

    def _create_client(self) -> Any:
        """Instantiate an AsyncQdrantClient configured for server URL mode."""
        if self._client_factory is not None:
            return self._client_factory()
        api_key = (getattr(settings, "QDRANT_API_KEY", "") or "").strip() or None
        return AsyncQdrantClient(
            url=str(getattr(settings, "QDRANT_URL", "http://localhost:6333")).strip(),
            api_key=api_key,
            timeout=float(getattr(settings, "QDRANT_TIMEOUT_SECONDS", 3.0)),
            prefer_grpc=bool(getattr(settings, "QDRANT_PREFER_GRPC", False)),
        )

    def _get_client(self) -> Any:
        """Return a per-running-event-loop AsyncQdrantClient instance safely."""
        loop = asyncio.get_running_loop()
        with self._lock:
            client = self._loop_clients.get(loop)
            if client is None:
                client = self._create_client()
                self._loop_clients[loop] = client
            return client

    def _is_in_backoff(self) -> bool:
        """Return True while Qdrant is inside its transient failure cooldown window."""
        return time.monotonic() < self._unhealthy_until

    def _mark_unhealthy(self, exc: Exception, operation: str) -> None:
        """Enter retry backoff window after a Qdrant failure and invalidate collection cache."""
        backoff = float(getattr(settings, "QDRANT_RETRY_BACKOFF_SECONDS", 15))
        self._unhealthy_until = time.monotonic() + backoff
        with self._lock:
            self._ensured_collections.clear()
        logger.warning(
            "Qdrant operation '%s' failed (%s). Entering %ss retry backoff.",
            operation,
            exc,
            int(backoff),
        )

    def _mark_healthy(self) -> None:
        """Reset transient failure backoff after a successful Qdrant call."""
        self._unhealthy_until = 0.0

    def resolve_collection_name(self, is_student: bool = False) -> str:
        """Resolve Qdrant collection name with automatic test-DB isolation prefix."""
        base = (
            getattr(settings, "STUDENT_VECTOR_COLLECTION", "student_chunks")
            if is_student
            else getattr(settings, "VECTOR_COLLECTION", "document_chunks")
        )
        custom_prefix = (getattr(settings, "QDRANT_COLLECTION_PREFIX", "") or "").strip()
        db_name = (getattr(settings, "DB_NAME", "") or "").strip()
        test_prefix = f"{db_name}_" if "test" in db_name.lower() else ""
        return f"{test_prefix}{custom_prefix}{base}"

    def _scope_targets(self, scope: str) -> Tuple[bool, ...]:
        """Return tuple of is_student flags matching the requested scope."""
        norm = (scope or "all").strip().lower()
        if norm == "official":
            return (False,)
        if norm == "student":
            return (True,)
        return (False, True)

    async def ensure_collection(
        self,
        collection_name: Optional[str] = None,
        *,
        is_student: bool = False,
        recreate: bool = False,
    ) -> str:
        """Ensure Qdrant collection and required payload indexes exist."""
        coll_name = collection_name or self.resolve_collection_name(is_student=is_student)
        if not recreate and coll_name in self._ensured_collections:
            return coll_name

        client = self._get_client()
        exists = await client.collection_exists(coll_name)
        if recreate and exists:
            await client.delete_collection(collection_name=coll_name)
            exists = False
            self._ensured_collections.discard(coll_name)

        if not exists:
            vector_size = int(getattr(settings, "EMBEDDING_DIMENSION", 768))
            vectors_cfg = models.VectorParams(
                size=vector_size,
                distance=models.Distance.COSINE,
            )
            if is_student:
                await client.create_collection(
                    collection_name=coll_name,
                    vectors_config=vectors_cfg,
                    hnsw_config=models.HnswConfigDiff(payload_m=16, m=0),
                )
            else:
                await client.create_collection(
                    collection_name=coll_name,
                    vectors_config=vectors_cfg,
                )

        if is_student:
            await client.create_payload_index(
                collection_name=coll_name,
                field_name="metadata.student_id",
                field_schema=models.KeywordIndexParams(
                    type=models.KeywordIndexType.KEYWORD,
                    is_tenant=True,
                ),
                wait=True,
            )
            await client.create_payload_index(
                collection_name=coll_name,
                field_name="metadata.doc_id",
                field_schema=models.PayloadSchemaType.KEYWORD,
                wait=True,
            )
        else:
            for field_name in ("metadata.category", "metadata.doc_id", "metadata.scope"):
                await client.create_payload_index(
                    collection_name=coll_name,
                    field_name=field_name,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                    wait=True,
                )

        self._ensured_collections.add(coll_name)
        self._mark_healthy()
        return coll_name

    async def ensure_ready(self, recreate: bool = False) -> None:
        """Ensure both official and student Qdrant collections are initialized."""
        if not recreate and self._is_in_backoff() and getattr(settings, "QDRANT_FAIL_OPEN", True):
            return
        try:
            await self.ensure_collection(is_student=False, recreate=recreate)
            await self.ensure_collection(is_student=True, recreate=recreate)
        except Exception as exc:
            self._mark_unhealthy(exc, "ensure_ready")
            if recreate or not getattr(settings, "QDRANT_FAIL_OPEN", True):
                raise

    async def upsert_chunks_to_qdrant(
        self,
        chunks: List[Dict[str, Any]],
        *,
        is_student: bool,
        batch_size: int = 100,
    ) -> Dict[str, Any]:
        """Convert valid chunks to deterministic Qdrant PointStructs and upsert in batches."""
        coll_name = await self.ensure_collection(is_student=is_student)
        expected_dim = int(getattr(settings, "EMBEDDING_DIMENSION", 768))

        points: List[models.PointStruct] = []
        skipped = 0
        skipped_reasons: Dict[str, int] = {}

        for chunk in chunks:
            if _is_system_marker(chunk):
                skipped += 1
                skipped_reasons["system_marker"] = skipped_reasons.get("system_marker", 0) + 1
                continue

            chunk_id = str(chunk.get("chunk_id") or "").strip()
            if not chunk_id:
                skipped += 1
                skipped_reasons["missing_chunk_id"] = skipped_reasons.get("missing_chunk_id", 0) + 1
                logger.warning("Skipping Qdrant upsert for chunk without chunk_id")
                continue

            emb = chunk.get("embedding")
            if not isinstance(emb, (list, tuple)) or len(emb) != expected_dim:
                skipped += 1
                skipped_reasons["invalid_embedding_dimension"] = (
                    skipped_reasons.get("invalid_embedding_dimension", 0) + 1
                )
                logger.warning(
                    "Skipping Qdrant upsert for chunk_id=%s: expected embedding dim %d, got %s",
                    chunk_id,
                    expected_dim,
                    len(emb) if isinstance(emb, (list, tuple)) else type(emb).__name__,
                )
                continue

            try:
                vector = [float(x) for x in emb]
            except (TypeError, ValueError):
                skipped += 1
                skipped_reasons["invalid_embedding_values"] = (
                    skipped_reasons.get("invalid_embedding_values", 0) + 1
                )
                logger.warning("Skipping Qdrant upsert for chunk_id=%s: non-numeric embedding", chunk_id)
                continue

            payload = _build_payload(chunk, is_student=is_student)
            points.append(
                models.PointStruct(
                    id=make_point_id(coll_name, chunk_id),
                    vector=vector,
                    payload=payload,
                )
            )

        if points:
            client = self._get_client()
            step = max(1, int(batch_size))
            for start in range(0, len(points), step):
                batch = points[start : start + step]
                await client.upsert(collection_name=coll_name, points=batch, wait=True)

        self._mark_healthy()
        return {
            "collection": coll_name,
            "upserted": len(points),
            "skipped": skipped,
            "skipped_reasons": skipped_reasons,
        }

    async def insert_chunks(self, chunks: List[Dict[str, Any]], scope: str = "official") -> int:
        """Persist chunks to MongoDB first, then dual-write vectors to Qdrant with fail-open/rollback."""
        if not chunks:
            return 0

        first_meta = chunks[0].get("metadata", {}) if chunks else {}
        is_student = (
            scope == "student"
            or first_meta.get("scope") == "student"
            or bool(first_meta.get("student_id"))
        )

        inserted_count = await super().insert_chunks(chunks=chunks, scope=scope)
        if inserted_count == 0:
            return 0

        target_coll = self.student_collection if is_student else self.collection
        inserted_mongo_ids = [c["_id"] for c in chunks if "_id" in c]
        inserted_chunk_ids = [c.get("chunk_id") for c in chunks if c.get("chunk_id")]

        async def _rollback_mongo() -> None:
            if inserted_mongo_ids:
                await target_coll.delete_many({"_id": {"$in": inserted_mongo_ids}})
            elif inserted_chunk_ids:
                await target_coll.delete_many({"chunk_id": {"$in": inserted_chunk_ids}})

        if self._is_in_backoff():
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                logger.warning(
                    "Qdrant is in backoff during insert_chunks; kept %d MongoDB chunks. "
                    "Run scripts/db/sync_mongo_to_qdrant.py to reconcile.",
                    inserted_count,
                )
                return inserted_count
            await _rollback_mongo()
            raise RuntimeError("Qdrant is in backoff window and QDRANT_FAIL_OPEN=false")

        try:
            await self.upsert_chunks_to_qdrant(chunks, is_student=is_student)
            return inserted_count
        except Exception as exc:
            self._mark_unhealthy(exc, "insert_chunks")
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                logger.warning(
                    "Qdrant dual-write failed during insert_chunks; MongoDB kept %d chunks (%s). "
                    "Run scripts/db/sync_mongo_to_qdrant.py to reconcile.",
                    inserted_count,
                    exc,
                )
                return inserted_count
            await _rollback_mongo()
            raise

    @staticmethod
    def _build_official_filter(clean_categories: List[str]) -> models.Filter:
        """Build Qdrant pre-filter excluding system markers and scoping official categories."""
        must_not = [
            models.FieldCondition(
                key="chunk_id",
                match=models.MatchValue(value=_SYSTEM_MARKER_CHUNK_ID),
            ),
            models.FieldCondition(
                key="metadata.filename",
                match=models.MatchValue(value=_SYSTEM_MARKER_FILENAME),
            ),
        ]
        must: List[models.Condition] = []
        if clean_categories:
            must.append(
                models.FieldCondition(
                    key="metadata.category",
                    match=models.MatchAny(any=clean_categories),
                )
            )
        return models.Filter(must=must or None, must_not=must_not)

    @staticmethod
    def _build_student_filter(student_id: str) -> models.Filter:
        """Build strict tenant-isolated filter on metadata.student_id."""
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="metadata.student_id",
                    match=models.MatchValue(value=student_id),
                )
            ]
        )

    async def _query_qdrant_scope(
        self,
        *,
        is_student: bool,
        query_vector: List[float],
        query_filter: models.Filter,
        candidate_limit: int,
        query_text: str,
        top_k: int,
        required_student_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Query a single Qdrant collection using AsyncQdrantClient.query_points() and re-score."""
        coll_name = await self.ensure_collection(is_student=is_student)
        client = self._get_client()
        response = await client.query_points(
            collection_name=coll_name,
            query=[float(x) for x in query_vector],
            query_filter=query_filter,
            limit=candidate_limit,
            with_payload=True,
            with_vectors=False,
        )
        raw_points = getattr(response, "points", response) or []

        candidates: List[Dict[str, Any]] = []
        for point in raw_points:
            payload = getattr(point, "payload", None) or {}
            if not isinstance(payload, dict):
                continue
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            if required_student_id is not None:
                if str(meta.get("student_id") or "").strip() != required_student_id:
                    continue
            candidates.append(
                {
                    "chunk_id": str(payload.get("chunk_id") or ""),
                    "text": str(payload.get("text") or ""),
                    "metadata": dict(meta),
                    "vector_score": float(getattr(point, "score", 0.0) or 0.0),
                }
            )

        self._mark_healthy()
        return self._score_and_rank_chunks(candidates, query_text=query_text, top_k=top_k)

    async def search_similar_chunks(
        self,
        query_vector: List[float],
        top_k: int = 10,
        query_text: str = "",
        student_id: Optional[str] = None,
        scope: Optional[str] = "all",
        categories: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Search Qdrant via query_points with strict tenant/category filters and fail-open fallback."""
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        target_scope = (scope or "all").lower().strip()
        clean_categories = [c.strip().lower() for c in (categories or []) if c and c.strip()]

        search_official = target_scope in ("official", "all")
        search_student = target_scope in ("student", "all") and bool(clean_sid)
        if not search_official and not search_student:
            return []

        if self._is_in_backoff():
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                return await super().search_similar_chunks(
                    query_vector=query_vector,
                    top_k=top_k,
                    query_text=query_text,
                    student_id=clean_sid,
                    scope=target_scope,
                    categories=clean_categories,
                )
            raise RuntimeError("Qdrant is in backoff window and QDRANT_FAIL_OPEN=false")

        candidate_limit = max(top_k * 3, 20)
        merged_results: List[Dict[str, Any]] = []

        if search_official:
            try:
                off_results = await self._query_qdrant_scope(
                    is_student=False,
                    query_vector=query_vector,
                    query_filter=self._build_official_filter(clean_categories),
                    candidate_limit=candidate_limit,
                    query_text=query_text,
                    top_k=top_k,
                )
                merged_results.extend(off_results)
            except Exception as exc:
                self._mark_unhealthy(exc, "search_official")
                if not getattr(settings, "QDRANT_FAIL_OPEN", True):
                    raise
                fallback_off = await super().search_similar_chunks(
                    query_vector=query_vector,
                    top_k=top_k,
                    query_text=query_text,
                    student_id=None,
                    scope="official",
                    categories=clean_categories,
                )
                merged_results.extend(fallback_off)

        if search_student and clean_sid:
            try:
                stu_results = await self._query_qdrant_scope(
                    is_student=True,
                    query_vector=query_vector,
                    query_filter=self._build_student_filter(clean_sid),
                    candidate_limit=candidate_limit,
                    query_text=query_text,
                    top_k=top_k,
                    required_student_id=clean_sid,
                )
                merged_results.extend(stu_results)
            except Exception as exc:
                self._mark_unhealthy(exc, "search_student")
                if not getattr(settings, "QDRANT_FAIL_OPEN", True):
                    raise
                fallback_stu = await super().search_similar_chunks(
                    query_vector=query_vector,
                    top_k=top_k,
                    query_text=query_text,
                    student_id=clean_sid,
                    scope="student",
                    categories=None,
                )
                merged_results.extend(fallback_stu)

        merged_results.sort(key=lambda item: item["score"], reverse=True)
        return merged_results[:top_k]

    async def delete_vectors_by_doc_id(self, doc_id: str, scope: str = "all") -> int:
        """Delete Qdrant points matching metadata.doc_id across requested scopes."""
        if not doc_id:
            return 0

        if self._is_in_backoff():
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                logger.warning("Qdrant in backoff; skipped delete_vectors_by_doc_id for doc_id=%s", doc_id)
                return 0
            raise RuntimeError("Qdrant is in backoff window and QDRANT_FAIL_OPEN=false")

        doc_filter = models.Filter(
            must=[models.FieldCondition(key="metadata.doc_id", match=models.MatchValue(value=doc_id))]
        )
        selector = models.FilterSelector(filter=doc_filter)
        deleted_scopes = 0

        try:
            client = self._get_client()
            for is_student in self._scope_targets(scope):
                coll_name = self.resolve_collection_name(is_student=is_student)
                if not await client.collection_exists(coll_name):
                    continue
                await client.delete(collection_name=coll_name, points_selector=selector, wait=True)
                deleted_scopes += 1
            self._mark_healthy()
            return deleted_scopes
        except Exception as exc:
            self._mark_unhealthy(exc, "delete_vectors_by_doc_id")
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                return 0
            raise

    async def delete_by_doc_id(self, doc_id: str) -> int:
        """Delete chunks from MongoDB Source of Truth and synchronize deletions to Qdrant."""
        deleted_mongo = await super().delete_by_doc_id(doc_id)
        await self.delete_vectors_by_doc_id(doc_id, scope="all")
        return deleted_mongo

    async def sync_title_metadata(self, doc_id: str, new_title: str, scope: str = "all") -> None:
        """Update only metadata.title in Qdrant without overwriting other metadata fields."""
        if not doc_id:
            return

        if self._is_in_backoff():
            if getattr(settings, "QDRANT_FAIL_OPEN", True):
                logger.warning("Qdrant in backoff; skipped sync_title_metadata for doc_id=%s", doc_id)
                return
            raise RuntimeError("Qdrant is in backoff window and QDRANT_FAIL_OPEN=false")

        doc_filter = models.Filter(
            must=[models.FieldCondition(key="metadata.doc_id", match=models.MatchValue(value=doc_id))]
        )
        try:
            client = self._get_client()
            for is_student in self._scope_targets(scope):
                coll_name = self.resolve_collection_name(is_student=is_student)
                if not await client.collection_exists(coll_name):
                    continue
                await client.set_payload(
                    collection_name=coll_name,
                    payload={"title": new_title},
                    key="metadata",
                    points=doc_filter,
                    wait=True,
                )
            self._mark_healthy()
        except Exception as exc:
            self._mark_unhealthy(exc, "sync_title_metadata")
            if not getattr(settings, "QDRANT_FAIL_OPEN", True):
                raise

    async def ping_vector_store(self) -> Dict[str, Any]:
        """Probe Qdrant server readiness for /health diagnostics."""
        url = str(getattr(settings, "QDRANT_URL", "http://localhost:6333")).strip()
        probe_timeout = min(float(getattr(settings, "QDRANT_TIMEOUT_SECONDS", 3.0)), 1.5)
        try:
            client = self._get_client()
            await asyncio.wait_for(client.get_collections(), timeout=probe_timeout)
            self._mark_healthy()
            return {
                "backend": "qdrant",
                "status": "connected",
                "url": url,
                "collections": {
                    "official": self.resolve_collection_name(is_student=False),
                    "student": self.resolve_collection_name(is_student=True),
                },
            }
        except Exception as exc:
            return {
                "backend": "qdrant",
                "status": "disconnected",
                "url": url,
                "fail_open": bool(getattr(settings, "QDRANT_FAIL_OPEN", True)),
                "error": str(exc),
            }

    async def close(self) -> None:
        """Close all per-loop AsyncQdrantClient instances cleanly."""
        with self._lock:
            loop_items = list(self._loop_clients.items())
            self._loop_clients.clear()
            self._ensured_collections.clear()

        for loop, client in loop_items:
            close_fn = getattr(client, "close", None)
            if not callable(close_fn) or loop.is_closed():
                continue
            try:
                res = close_fn()
                if asyncio.iscoroutine(res) or asyncio.isfuture(res):
                    await res
            except Exception as exc:
                logger.debug("Ignoring Qdrant client close warning: %s", exc)
