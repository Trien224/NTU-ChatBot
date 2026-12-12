"""Unit tests for QdrantVectorRepository, RoutingVectorRepository, and dual-write behavior."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi.testclient import TestClient
import pytest
from qdrant_client import models

from app.core.config import settings
from app.db.repositories.qdrant_repo import QdrantVectorRepository, make_point_id
from app.db.repositories.vector_repo import RoutingVectorRepository, VectorRepository
from app.services.rag.embedding import generate_pseudo_embedding


def _get_nested(mapping: Dict[str, Any], dotted_key: str) -> Any:
    """Resolve dotted field paths like 'metadata.student_id' from a payload dict."""
    curr: Any = mapping
    for part in dotted_key.split("."):
        if not isinstance(curr, dict):
            return None
        curr = curr.get(part)
    return curr


def _matches_condition(payload: Dict[str, Any], cond: models.FieldCondition) -> bool:
    """Evaluate a Qdrant FieldCondition against a stored payload dict."""
    val = _get_nested(payload, cond.key)
    match = cond.match
    if isinstance(match, models.MatchValue):
        return val == match.value
    if isinstance(match, models.MatchAny):
        return val in list(match.any)
    return True


def _matches_filter(payload: Dict[str, Any], flt: Optional[models.Filter]) -> bool:
    """Evaluate Qdrant Filter (must / must_not) against a stored payload dict."""
    if flt is None:
        return True
    for cond in flt.must or []:
        if isinstance(cond, models.FieldCondition) and not _matches_condition(payload, cond):
            return False
    for cond in flt.must_not or []:
        if isinstance(cond, models.FieldCondition) and _matches_condition(payload, cond):
            return False
    return True


class _FakeAsyncQdrantClient:
    """In-memory async fake mirroring AsyncQdrantClient APIs used by QdrantVectorRepository."""

    def __init__(
        self,
        *,
        fail_on: Optional[set[str]] = None,
    ) -> None:
        self.fail_on: set[str] = fail_on or set()
        self.collections: Dict[str, Dict[str, Any]] = {}
        self.payload_indexes: Dict[str, Dict[str, Any]] = {}
        self.points: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.query_calls: List[Dict[str, Any]] = []
        self.set_payload_calls: List[Dict[str, Any]] = []
        self.delete_calls: List[Dict[str, Any]] = []
        self.upsert_calls: List[Dict[str, Any]] = []
        self.collection_exists_calls: List[str] = []
        self.create_collection_calls: List[str] = []
        self.closed: bool = False

    def _maybe_fail(self, op: str) -> None:
        if op in self.fail_on:
            raise ConnectionError(f"Simulated Qdrant outage on '{op}'")

    async def collection_exists(self, collection_name: str) -> bool:
        self.collection_exists_calls.append(collection_name)
        self._maybe_fail("collection_exists")
        return collection_name in self.collections

    async def delete_collection(self, collection_name: str) -> bool:
        self._maybe_fail("delete_collection")
        self.collections.pop(collection_name, None)
        self.payload_indexes.pop(collection_name, None)
        self.points.pop(collection_name, None)
        return True

    async def create_collection(
        self,
        collection_name: str,
        vectors_config: Any,
        hnsw_config: Any = None,
    ) -> bool:
        self.create_collection_calls.append(collection_name)
        self._maybe_fail("create_collection")
        self.collections[collection_name] = {
            "vectors_config": vectors_config,
            "hnsw_config": hnsw_config,
        }
        self.payload_indexes.setdefault(collection_name, {})
        self.points.setdefault(collection_name, {})
        return True

    async def create_payload_index(
        self,
        collection_name: str,
        field_name: str,
        field_schema: Any = None,
        wait: bool = True,
    ) -> SimpleNamespace:
        _ = wait
        self._maybe_fail("create_payload_index")
        self.payload_indexes.setdefault(collection_name, {})[field_name] = field_schema
        return SimpleNamespace(status="completed")

    async def upsert(
        self,
        collection_name: str,
        points: List[models.PointStruct],
        wait: bool = True,
    ) -> SimpleNamespace:
        _ = wait
        self._maybe_fail("upsert")
        self.upsert_calls.append({"collection_name": collection_name, "count": len(points)})
        coll_points = self.points.setdefault(collection_name, {})
        for pt in points:
            coll_points[str(pt.id)] = {
                "vector": list(pt.vector),
                "payload": copy.deepcopy(pt.payload),
            }
        return SimpleNamespace(status="completed")

    async def query_points(
        self,
        collection_name: str,
        query: List[float],
        query_filter: Optional[models.Filter] = None,
        limit: int = 10,
        with_payload: bool = True,
        with_vectors: bool = False,
    ) -> SimpleNamespace:
        _ = with_payload, with_vectors
        self._maybe_fail("query_points")
        self.query_calls.append(
            {
                "collection_name": collection_name,
                "query_filter": query_filter,
                "limit": limit,
            }
        )
        stored = self.points.get(collection_name, {})
        scored: List[SimpleNamespace] = []
        for pid, entry in stored.items():
            payload = entry["payload"]
            if not _matches_filter(payload, query_filter):
                continue
            vec = entry["vector"]
            dot = sum(a * b for a, b in zip(query, vec))
            scored.append(
                SimpleNamespace(
                    id=pid,
                    score=float(dot),
                    payload=copy.deepcopy(payload),
                )
            )
        scored.sort(key=lambda p: p.score, reverse=True)
        return SimpleNamespace(points=scored[:limit])

    async def delete(
        self,
        collection_name: str,
        points_selector: Any,
        wait: bool = True,
    ) -> SimpleNamespace:
        _ = wait
        self._maybe_fail("delete")
        self.delete_calls.append(
            {
                "collection_name": collection_name,
                "points_selector": points_selector,
            }
        )
        flt = getattr(points_selector, "filter", None)
        coll_points = self.points.get(collection_name, {})
        to_delete = [
            pid for pid, entry in coll_points.items() if _matches_filter(entry["payload"], flt)
        ]
        for pid in to_delete:
            del coll_points[pid]
        return SimpleNamespace(status="completed")

    async def set_payload(
        self,
        collection_name: str,
        payload: Dict[str, Any],
        points: Any,
        key: Optional[str] = None,
        wait: bool = True,
    ) -> SimpleNamespace:
        _ = wait
        self._maybe_fail("set_payload")
        self.set_payload_calls.append(
            {
                "collection_name": collection_name,
                "payload": copy.deepcopy(payload),
                "points": points,
                "key": key,
            }
        )
        coll_points = self.points.get(collection_name, {})
        for entry in coll_points.values():
            if isinstance(points, models.Filter) and not _matches_filter(entry["payload"], points):
                continue
            if key:
                target = entry["payload"].setdefault(key, {})
                if isinstance(target, dict):
                    target.update(copy.deepcopy(payload))
            else:
                entry["payload"].update(copy.deepcopy(payload))
        return SimpleNamespace(status="completed")

    async def count(self, collection_name: str, exact: bool = True) -> SimpleNamespace:
        _ = exact
        self._maybe_fail("count")
        return SimpleNamespace(count=len(self.points.get(collection_name, {})))

    async def get_collections(self) -> SimpleNamespace:
        self._maybe_fail("get_collections")
        return SimpleNamespace(
            collections=[SimpleNamespace(name=name) for name in self.collections]
        )

    async def close(self) -> None:
        self.closed = True


async def test_make_point_id_deterministic_and_upsert_filtering() -> None:
    """Verify deterministic UUIDv5 IDs, marker/dim skips, JSON-safe payload, and idempotency."""
    pid_1 = make_point_id("ntu_edubot_test_db_document_chunks", "doc1_chunk_0001")
    pid_2 = make_point_id("ntu_edubot_test_db_document_chunks", "doc1_chunk_0001")
    pid_other_coll = make_point_id("other_coll", "doc1_chunk_0001")
    assert pid_1 == pid_2
    assert pid_1 != pid_other_coll

    fake_client = _FakeAsyncQdrantClient()
    repo = QdrantVectorRepository(client_factory=lambda: fake_client)
    valid_vec = generate_pseudo_embedding("Học bổng khuyến khích học tập Điều 12")

    chunks = [
        {
            "_id": ObjectId(),
            "chunk_id": "__init_system_marker__",
            "text": "System marker",
            "embedding": valid_vec,
            "metadata": {"doc_id": "__init__", "filename": "init_system.txt"},
        },
        {
            "_id": ObjectId(),
            "chunk_id": "marker_by_filename",
            "text": "Init text",
            "embedding": valid_vec,
            "metadata": {"doc_id": "d0", "filename": "init_system.txt"},
        },
        {
            "_id": ObjectId(),
            "chunk_id": "bad_dim_chunk",
            "text": "Wrong vector dimension",
            "embedding": [0.1, 0.2, 0.3],
            "metadata": {"doc_id": "d_bad", "filename": "bad.txt"},
        },
        {
            "_id": ObjectId(),
            "chunk_id": "valid_chunk_0001",
            "text": "Điều 12. Tiêu chuẩn xét cấp học bổng Khuyến khích học tập.",
            "embedding": valid_vec,
            "metadata": {
                "doc_id": "doc_official_1",
                "filename": "quy_che.txt",
                "title": "Quy chế",
                "created_at": datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc),
                "source_path": Path("data_sample/quy_che.txt"),
            },
        },
    ]

    res1 = await repo.upsert_chunks_to_qdrant(chunks, is_student=False, batch_size=2)
    res2 = await repo.upsert_chunks_to_qdrant(chunks, is_student=False, batch_size=2)

    assert res1["upserted"] == 1
    assert res1["skipped"] == 3
    assert res1["skipped_reasons"]["system_marker"] == 2
    assert res1["skipped_reasons"]["invalid_embedding_dimension"] == 1
    assert res2["upserted"] == 1

    coll_name = res1["collection"]
    assert len(fake_client.points[coll_name]) == 1

    stored_entry = next(iter(fake_client.points[coll_name].values()))
    stored_payload = stored_entry["payload"]
    assert "_id" not in stored_payload
    assert "embedding" not in stored_payload
    assert stored_payload["metadata"]["category"] == "rules"
    assert stored_payload["metadata"]["scope"] == "official"
    assert isinstance(stored_payload["metadata"]["created_at"], str)
    assert isinstance(stored_payload["metadata"]["source_path"], str)
    json.dumps(stored_payload)


async def test_search_similar_chunks_uses_query_points_with_tenant_and_category_filters() -> None:
    """Verify query_points() usage, HnswConfigDiff + is_tenant index, anti-IDOR, and category filter."""
    fake_client = _FakeAsyncQdrantClient()
    repo = QdrantVectorRepository(client_factory=lambda: fake_client)

    q_hb = "Điều 12 học bổng khuyến khích học tập"
    vec_hb = generate_pseudo_embedding(q_hb)
    vec_datn = generate_pseudo_embedding("Điều 2 đồ án tốt nghiệp ĐATN")
    vec_stu_a = generate_pseudo_embedding("Bảng điểm sinh viên A học bổng")
    vec_stu_b = generate_pseudo_embedding("Bảng điểm sinh viên B bí mật học bổng")

    await repo.upsert_chunks_to_qdrant(
        [
            {
                "chunk_id": "off_rules_1",
                "text": "Điều 12. Học bổng khuyến khích học tập dành cho sinh viên GPA >= 3.20.",
                "embedding": vec_hb,
                "metadata": {"doc_id": "d_rules", "category": "rules", "title": "Quy chế"},
            },
            {
                "chunk_id": "off_datn_1",
                "text": "Điều 2. Quy định đồ án tốt nghiệp ĐATN và học bổng.",
                "embedding": vec_datn,
                "metadata": {"doc_id": "d_datn", "category": "datn", "title": "ĐATN"},
            },
        ],
        is_student=False,
    )
    await repo.upsert_chunks_to_qdrant(
        [
            {
                "chunk_id": "stu_a_1",
                "text": "Bảng điểm học bổng của sinh viên STU_A GPA 3.70.",
                "embedding": vec_stu_a,
                "metadata": {"doc_id": "doc_a", "student_id": "STU_A", "title": "Điểm A"},
            },
            {
                "chunk_id": "stu_b_1",
                "text": "Bảng điểm học bổng của sinh viên STU_B GPA 3.95 SECRET_B.",
                "embedding": vec_stu_b,
                "metadata": {"doc_id": "doc_b", "student_id": "STU_B", "title": "Điểm B"},
            },
        ],
        is_student=True,
    )

    stu_coll = repo.resolve_collection_name(is_student=True)
    stu_hnsw = fake_client.collections[stu_coll]["hnsw_config"]
    assert isinstance(stu_hnsw, models.HnswConfigDiff)
    assert stu_hnsw.payload_m == 16 and stu_hnsw.m == 0

    stu_id_idx = fake_client.payload_indexes[stu_coll]["metadata.student_id"]
    assert isinstance(stu_id_idx, models.KeywordIndexParams)
    assert stu_id_idx.type == models.KeywordIndexType.KEYWORD
    assert stu_id_idx.is_tenant is True
    assert "metadata.doc_id" in fake_client.payload_indexes[stu_coll]

    # Category filtering on official scope
    datn_results = await repo.search_similar_chunks(
        query_vector=vec_datn,
        top_k=5,
        query_text="đồ án tốt nghiệp ĐATN",
        scope="official",
        categories=["datn"],
    )
    assert len(datn_results) == 1
    assert datn_results[0]["chunk_id"] == "off_datn_1"

    # Strict multi-tenant isolation on student scope
    stu_a_results = await repo.search_similar_chunks(
        query_vector=vec_stu_b,
        top_k=5,
        query_text="bảng điểm học bổng",
        student_id="STU_A",
        scope="student",
    )
    assert [r["chunk_id"] for r in stu_a_results] == ["stu_a_1"]
    assert all(r["metadata"]["student_id"] == "STU_A" for r in stu_a_results)

    # Missing student_id must NEVER query student_chunks
    calls_before = len(fake_client.query_calls)
    no_sid_results = await repo.search_similar_chunks(
        query_vector=vec_stu_a,
        top_k=5,
        query_text="bảng điểm học bổng",
        student_id=None,
        scope="student",
    )
    assert no_sid_results == []
    assert len(fake_client.query_calls) == calls_before


async def test_sync_title_metadata_and_delete_vectors_by_doc_id() -> None:
    """Verify set_payload uses key='metadata' without clobbering fields and FilterSelector delete."""
    fake_client = _FakeAsyncQdrantClient()
    repo = QdrantVectorRepository(client_factory=lambda: fake_client)
    vec = generate_pseudo_embedding("Quy chế đào tạo tín chỉ NTU")

    await repo.upsert_chunks_to_qdrant(
        [
            {
                "chunk_id": "doc_rename_1",
                "text": "Nội dung quy chế đào tạo tín chỉ.",
                "embedding": vec,
                "metadata": {
                    "doc_id": "doc_rename",
                    "title": "Tiêu đề cũ",
                    "category": "datn",
                    "filename": "datn.txt",
                },
            }
        ],
        is_student=False,
    )

    await repo.sync_title_metadata("doc_rename", "Tiêu đề mới", scope="official")

    assert len(fake_client.set_payload_calls) == 1
    call = fake_client.set_payload_calls[0]
    assert call["key"] == "metadata"
    assert call["payload"] == {"title": "Tiêu đề mới"}

    off_coll = repo.resolve_collection_name(is_student=False)
    stored_meta = next(iter(fake_client.points[off_coll].values()))["payload"]["metadata"]
    assert stored_meta["title"] == "Tiêu đề mới"
    assert stored_meta["category"] == "datn"
    assert stored_meta["filename"] == "datn.txt"
    assert stored_meta["doc_id"] == "doc_rename"

    deleted_scopes = await repo.delete_vectors_by_doc_id("doc_rename", scope="official")
    assert deleted_scopes == 1
    assert len(fake_client.points[off_coll]) == 0
    assert isinstance(fake_client.delete_calls[-1]["points_selector"], models.FilterSelector)


async def test_fail_open_fallback_and_fail_closed_rollback(
    test_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify fail-open fallback to MongoDB and fail-closed rollback of MongoDB inserts."""
    # 1. Fail-open on search outage falls back cleanly to MongoDB
    broken_search_client = _FakeAsyncQdrantClient(fail_on={"query_points"})
    repo_open = QdrantVectorRepository(client_factory=lambda: broken_search_client)
    monkeypatch.setattr(settings, "QDRANT_FAIL_OPEN", True)
    monkeypatch.setattr(settings, "QDRANT_RETRY_BACKOFF_SECONDS", 15)

    q_text = "Điều kiện xét học bổng khuyến khích học tập"
    q_vec = generate_pseudo_embedding(q_text)
    fallback_res = await repo_open.search_similar_chunks(
        query_vector=q_vec,
        top_k=3,
        query_text=q_text,
        scope="official",
        categories=["rules"],
    )
    assert len(fallback_res) >= 1
    assert repo_open._is_in_backoff() is True

    # 2. Fail-open on insert_chunks keeps MongoDB chunks intact
    broken_upsert_client = _FakeAsyncQdrantClient(fail_on={"upsert"})
    repo_insert_open = QdrantVectorRepository(client_factory=lambda: broken_upsert_client)
    doc_open_id = "test_qdrant_fail_open_doc"
    test_db[settings.VECTOR_COLLECTION].delete_many({"metadata.doc_id": doc_open_id})
    try:
        inserted = await repo_insert_open.insert_chunks(
            [
                {
                    "chunk_id": f"{doc_open_id}_0001",
                    "text": "Quy định thử nghiệm fail-open.",
                    "embedding": q_vec,
                    "metadata": {"doc_id": doc_open_id, "scope": "official", "category": "rules"},
                }
            ],
            scope="official",
        )
        assert inserted == 1
        assert test_db[settings.VECTOR_COLLECTION].count_documents({"metadata.doc_id": doc_open_id}) == 1
    finally:
        test_db[settings.VECTOR_COLLECTION].delete_many({"metadata.doc_id": doc_open_id})

    # 3. Fail-closed on insert_chunks rolls back MongoDB insert and re-raises
    monkeypatch.setattr(settings, "QDRANT_FAIL_OPEN", False)
    repo_insert_closed = QdrantVectorRepository(client_factory=lambda: broken_upsert_client)
    doc_closed_id = "test_qdrant_fail_closed_doc"
    test_db[settings.VECTOR_COLLECTION].delete_many({"metadata.doc_id": doc_closed_id})
    try:
        with pytest.raises(ConnectionError, match="Simulated Qdrant outage"):
            await repo_insert_closed.insert_chunks(
                [
                    {
                        "chunk_id": f"{doc_closed_id}_0001",
                        "text": "Quy định thử nghiệm fail-closed rollback.",
                        "embedding": q_vec,
                        "metadata": {"doc_id": doc_closed_id, "scope": "official", "category": "rules"},
                    }
                ],
                scope="official",
            )
        assert test_db[settings.VECTOR_COLLECTION].count_documents({"metadata.doc_id": doc_closed_id}) == 0
    finally:
        test_db[settings.VECTOR_COLLECTION].delete_many({"metadata.doc_id": doc_closed_id})


def test_collection_name_auto_prefixes_for_test_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Qdrant collections auto-prefix DB_NAME when DB_NAME contains 'test'."""
    repo = QdrantVectorRepository()

    monkeypatch.setattr(settings, "DB_NAME", "ntu_edubot_test_db")
    monkeypatch.setattr(settings, "QDRANT_COLLECTION_PREFIX", "")
    assert repo.resolve_collection_name(is_student=False) == "ntu_edubot_test_db_document_chunks"
    assert repo.resolve_collection_name(is_student=True) == "ntu_edubot_test_db_student_chunks"

    monkeypatch.setattr(settings, "DB_NAME", "ntu_edubot_db")
    monkeypatch.setattr(settings, "QDRANT_COLLECTION_PREFIX", "prod_")
    assert repo.resolve_collection_name(is_student=False) == "prod_document_chunks"
    assert repo.resolve_collection_name(is_student=True) == "prod_student_chunks"


async def test_routing_vector_repository_switches_backend_and_health_fail_open(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify RoutingVectorRepository switches active backend while keeping Source of Truth on MongoDB."""
    router_repo = RoutingVectorRepository()
    fake_client = _FakeAsyncQdrantClient(fail_on={"get_collections"})
    qdrant_repo = QdrantVectorRepository(client_factory=lambda: fake_client)
    router_repo._qdrant_repo = qdrant_repo

    monkeypatch.setattr(settings, "VECTOR_BACKEND", "mongodb")
    assert type(router_repo.active_repo) is VectorRepository
    mongo_ping = await router_repo.ping_vector_store()
    assert mongo_ping == {"backend": "mongodb", "status": "managed_by_mongodb"}

    monkeypatch.setattr(settings, "VECTOR_BACKEND", "qdrant")
    assert router_repo.active_repo is qdrant_repo
    assert router_repo.collection.name == settings.VECTOR_COLLECTION
    assert router_repo.student_collection.name == settings.STUDENT_VECTOR_COLLECTION

    # Even when Qdrant is disconnected and QDRANT_FAIL_OPEN=True, /health stays HTTP 200 healthy
    import app.main as main_module

    monkeypatch.setattr(main_module, "vector_repo", router_repo)
    monkeypatch.setattr(settings, "QDRANT_FAIL_OPEN", True)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["database"] == "connected"
    assert body["vector_store"]["backend"] == "qdrant"
    assert body["vector_store"]["status"] == "disconnected"


async def test_mark_unhealthy_clears_ensured_collections_and_recreates_after_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify _mark_unhealthy clears _ensured_collections so post-backoff queries re-ensure collections."""
    fake_client = _FakeAsyncQdrantClient()
    repo = QdrantVectorRepository(client_factory=lambda: fake_client)

    coll_name = await repo.ensure_collection(is_student=False)
    assert coll_name in repo._ensured_collections
    assert coll_name in fake_client.collections

    # Simulate Qdrant wiped/restarted empty and failing a search query
    fake_client.collections.clear()
    fake_client.payload_indexes.clear()
    fake_client.points.clear()
    fake_client.fail_on.add("query_points")
    monkeypatch.setattr(settings, "QDRANT_FAIL_OPEN", False)

    q_vec = generate_pseudo_embedding("Điều kiện xét học bổng NTU")
    with pytest.raises(ConnectionError, match="Simulated Qdrant outage"):
        await repo.search_similar_chunks(
            query_vector=q_vec,
            top_k=3,
            query_text="học bổng NTU",
            scope="official",
            categories=["rules"],
        )

    assert repo._ensured_collections == set()
    assert repo._is_in_backoff() is True

    exists_before = len(fake_client.collection_exists_calls)
    create_before = len(fake_client.create_collection_calls)

    # Simulate backoff expiry and Qdrant coming back online empty
    fake_client.fail_on.discard("query_points")
    repo._unhealthy_until = 0.0

    results = await repo.search_similar_chunks(
        query_vector=q_vec,
        top_k=3,
        query_text="học bổng NTU",
        scope="official",
        categories=["rules"],
    )

    assert results == []
    assert len(fake_client.collection_exists_calls) > exists_before
    assert len(fake_client.create_collection_calls) > create_before
    assert coll_name in fake_client.collections
    assert coll_name in repo._ensured_collections
    assert repo._is_in_backoff() is False
