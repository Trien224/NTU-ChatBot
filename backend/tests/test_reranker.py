"""Unit tests for the pure-Python LocalHybridReranker and local-only configuration."""
from __future__ import annotations

import copy
import logging
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.core.config import settings
from app.services.rag.reranker import LocalHybridReranker, local_reranker, rerank_chunks

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_EXPECTED_REQUIREMENTS = {
    "fastapi",
    "uvicorn",
    "motor",
    "pymongo",
    "qdrant-client",
    "google-genai",
    "pydantic",
    "pydantic-settings",
    "python-dotenv",
    "pypdf",
    "python-multipart",
    "httpx",
    "pillow",
    "python-docx",
    "opentelemetry-api",
    "opentelemetry-sdk",
    "opentelemetry-exporter-otlp-proto-http",
    "mcp",
}


def test_local_reranker_config_and_requirements_have_no_external_rerank_deps() -> None:
    """Ensure Settings and requirements.txt contain no external rerank keys or packages."""
    field_names = set(settings.model_fields.keys())
    assert not any("RERANK" in name for name in field_names)
    assert {name for name in field_names if name.endswith("_API_KEY")} <= {"QDRANT_API_KEY"}

    req_text = (PROJECT_ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    packages = {
        re.split(r"[<>=!~\[]", line.strip(), 1)[0].lower()
        for line in req_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert packages == _EXPECTED_REQUIREMENTS
    assert isinstance(local_reranker, LocalHybridReranker)


async def test_exact_article_clause_match_beats_higher_cosine_and_no_partial_article_match() -> None:
    """Exact Điều + Khoản metadata/heading match outranks higher-cosine mismatch without Điều 1 matching Điều 12."""
    chunks: List[Dict[str, Any]] = [
        {
            "chunk_id": "art12_c1",
            "text": "[Quy chế Đào tạo > Điều 12 > Khoản 1]\n1. Quy định chung về học bổng khuyến khích học tập.",
            "metadata": {
                "title": "Điều 12. Học bổng - Khoản 1",
                "article": "Điều 12",
                "clause": "Khoản 1",
            },
            "cosine_score": 0.92,
            "score": 0.88,
        },
        {
            "chunk_id": "art1_c2",
            "text": "[Quy chế Đào tạo > Điều 1 > Khoản 2]\n2. Phạm vi điều chỉnh và đối tượng áp dụng.",
            "metadata": {
                "title": "Điều 1. Phạm vi - Khoản 2",
                "article": "Điều 1",
                "clause": "Khoản 2",
            },
            "cosine_score": 0.55,
            "score": 0.78,
        },
        {
            "chunk_id": "art1_c1",
            "text": "[Quy chế Đào tạo > Điều 1 > Khoản 1]\n1. Văn bản này quy định đào tạo đại học.",
            "metadata": {
                "title": "Điều 1. Phạm vi - Khoản 1",
                "article": "Điều 1",
                "clause": "Khoản 1",
            },
            "cosine_score": 0.85,
            "score": 0.85,
        },
    ]

    ranked = await rerank_chunks(
        query="Điều 1 Khoản 2 phạm vi đối tượng áp dụng",
        chunks=chunks,
        top_n=3,
    )

    assert [c["chunk_id"] for c in ranked] == ["art1_c2", "art1_c1", "art12_c1"]
    assert ranked[0]["score"] >= 0.65
    assert ranked[0]["keyword_boost"] > ranked[2]["keyword_boost"]


async def test_unaccented_vietnamese_query_and_title_boost() -> None:
    """Accent-stripped queries still boost exact Vietnamese Điều/Khoản and title matches."""
    chunks: List[Dict[str, Any]] = [
        {
            "chunk_id": "other",
            "text": "[Quy chế Đào tạo > Điều 7]\nQuy định về đăng ký tín chỉ học kỳ phụ.",
            "metadata": {
                "title": "Điều 7. Đăng ký tín chỉ",
                "article": "Điều 7",
                "clause": "Khoản 1",
            },
            "cosine_score": 0.72,
            "score": 0.80,
        },
        {
            "chunk_id": "target",
            "text": "[Quy chế Đào tạo > Điều 12 > Khoản 2]\nMức học bổng Khuyến khích học tập loại Giỏi và Xuất sắc.",
            "metadata": {
                "title": "Điều 12. Học bổng Khuyến khích học tập - Khoản 2",
                "article": "Điều 12",
                "clause": "Khoản 2",
            },
            "cosine_score": 0.45,
            "score": 0.74,
        },
    ]

    ranked = await rerank_chunks(
        query="dieu 12 khoan 2 hoc bong khuyen khich hoc tap",
        chunks=chunks,
        top_n=2,
    )

    assert ranked[0]["chunk_id"] == "target"
    assert ranked[0]["score"] >= 0.65
    assert ranked[0]["rerank_score"] > ranked[1]["rerank_score"]


async def test_cosine_similarity_breaks_ties_when_keywords_equal() -> None:
    """When keyword boost is identical, higher cosine_score determines the winner."""
    chunks: List[Dict[str, Any]] = [
        {
            "chunk_id": "low_cos",
            "text": "Quy định mức điểm rèn luyện tối thiểu để xét học bổng NTU.",
            "metadata": {"title": "Quy định học bổng"},
            "cosine_score": 0.25,
            "score": 0.75,
        },
        {
            "chunk_id": "high_cos",
            "text": "Quy định mức điểm rèn luyện tối thiểu để xét học bổng NTU.",
            "metadata": {"title": "Quy định học bổng"},
            "cosine_score": 0.88,
            "score": 0.74,
        },
    ]

    ranked = await rerank_chunks(query="điểm rèn luyện xét học bổng", chunks=chunks, top_n=2)

    assert [c["chunk_id"] for c in ranked] == ["high_cos", "low_cos"]
    assert ranked[0]["cosine_score"] == 0.88
    assert ranked[0]["rerank_score"] > ranked[1]["rerank_score"]


async def test_edge_cases_immutability_noise_threshold_and_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify edge cases, non-mutation of inputs, noise filtering score, and rerank stage logs."""
    assert await rerank_chunks(query="học bổng", chunks=[], top_n=5) == []
    assert await rerank_chunks(
        query="học bổng",
        chunks=[{"chunk_id": "c1", "text": "Học bổng NTU", "score": 0.8}],
        top_n=0,
    ) == []

    sample_chunks: List[Dict[str, Any]] = [
        {"chunk_id": "a", "text": "Đoạn A về quy chế học vụ", "cosine_score": 0.3, "score": 0.76},
        {"chunk_id": "b", "text": "Đoạn B về tín chỉ học phần", "cosine_score": 0.4, "score": 0.79},
    ]
    snapshot = copy.deepcopy(sample_chunks)

    empty_q_res = await rerank_chunks(query="   ", chunks=sample_chunks, top_n=1)
    assert [c["chunk_id"] for c in empty_q_res] == ["a"]
    assert sample_chunks == snapshot

    noise_chunks: List[Dict[str, Any]] = [
        {
            "chunk_id": "noise",
            "text": "Nội dung hướng dẫn gửi xe ở tầng hầm ký túc xá.",
            "metadata": {"title": "Ký túc xá"},
            "cosine_score": 0.05,
            "score": 0.72,
        },
        {
            "chunk_id": "match",
            "text": "[Điều 12]\nĐiều kiện xét học bổng khuyến khích học tập dựa trên GPA và ĐRL.",
            "metadata": {"title": "Điều 12. Học bổng", "article": "Điều 12"},
            "cosine_score": 0.05,
            "score": 0.73,
        },
    ]
    noise_snapshot = copy.deepcopy(noise_chunks)

    caplog.clear()
    with caplog.at_level(logging.INFO):
        ranked = await rerank_chunks(
            query="Điều 12 điều kiện xét học bổng khuyến khích học tập",
            chunks=noise_chunks,
            top_n=10,
        )

    assert noise_chunks == noise_snapshot
    assert len(ranked) == 2
    assert ranked[0]["chunk_id"] == "match"
    assert ranked[0]["score"] >= 0.65
    assert ranked[1]["chunk_id"] == "noise"
    assert ranked[1]["score"] < 0.65

    rerank_logs = [
        rec for rec in caplog.records if getattr(rec, "stage", None) == "rerank"
    ]
    assert rerank_logs
    last_meta = getattr(rerank_logs[-1], "meta", {})
    assert last_meta.get("provider") == "local_hybrid"
    assert last_meta.get("output_count") == 2
