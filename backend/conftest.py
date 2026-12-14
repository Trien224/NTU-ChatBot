"""Pytest fixtures providing strict MongoDB and filesystem isolation for NTU-EduBot."""
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Generator

import pymongo
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_DB_NAME = "ntu_edubot_test_db"
TEST_ADMIN_PIN = "NTU_TEST_PIN_2026"
TEST_ADMIN_SECRET = "ntu_test_hmac_secret_32bytes_minimum_key"
TEST_STUDENT_DEFAULT_PIN = "123456"

# Configure isolated test environment before importing app modules
os.environ["DB_NAME"] = TEST_DB_NAME
os.environ["MONGO_DB_NAME"] = TEST_DB_NAME
os.environ["ADMIN_PIN"] = TEST_ADMIN_PIN
os.environ["ADMIN_TOKEN_SECRET"] = TEST_ADMIN_SECRET
os.environ["STUDENT_DEFAULT_PIN"] = TEST_STUDENT_DEFAULT_PIN
os.environ["GUARDRAIL_LLM_JUDGE_ENABLED"] = "false"

from app.core.config import settings
from app.core.logging import setup_logging
from app.core.security import create_student_token
from app.core.telemetry import init_telemetry, shutdown_telemetry
from app.db.mongodb import mongo_manager
from app.db.repositories.chat_repo import get_default_gpa_config
from app.main import app
from app.services.rag.embedding import generate_pseudo_embedding
from app.utils.text_splitter import RegExTextSplitter

SEED_SPECS = [
    {
        "doc_id": "ntu_quy_che_2026",
        "filename": "quy_che_dao_tao_ntu.txt",
        "title": "Quy chế Đào tạo trình độ Đại học - Trường Đại học Nguyễn Trãi",
        "category": "rules",
    },
    {
        "doc_id": "ntu_datn_2026",
        "filename": "quy_dinh_datn_hoc_thuat_ntu.txt",
        "title": "Quy định Đồ án Tốt nghiệp & Liêm chính Học thuật NTU",
        "category": "datn",
    },
    {
        "doc_id": "ntu_dlib_guide_2026",
        "filename": "quy_dinh_dlib_ntu.txt",
        "title": "Quy định Khai thác Thư viện số & Học liệu Điện tử NTU",
        "category": "dlib",
    },
]


def _seed_isolated_database(db: pymongo.database.Database, storage_dir: Path) -> None:
    """Create the 6 official collections, indexes, 3 seed documents, and GPA config."""
    for coll_name in (
        settings.VECTOR_COLLECTION,
        settings.STUDENT_VECTOR_COLLECTION,
        settings.CHAT_COLLECTION,
        "chat_sessions",
        "students",
        "system_configs",
    ):
        if coll_name not in db.list_collection_names():
            db.create_collection(coll_name)

    doc_chunks = db[settings.VECTOR_COLLECTION]
    doc_chunks.create_index([("metadata.doc_id", pymongo.ASCENDING)], name="idx_metadata_doc_id")
    doc_chunks.create_index([("chunk_id", pymongo.ASCENDING)], unique=True, name="idx_chunk_id")
    doc_chunks.create_index([("metadata.scope", pymongo.ASCENDING)], name="idx_metadata_scope")
    doc_chunks.create_index([("metadata.category", pymongo.ASCENDING)], name="idx_metadata_category")

    stu_chunks = db[settings.STUDENT_VECTOR_COLLECTION]
    stu_chunks.create_index([("metadata.doc_id", pymongo.ASCENDING)], name="idx_stu_metadata_doc_id")
    stu_chunks.create_index([("chunk_id", pymongo.ASCENDING)], unique=True, name="idx_stu_chunk_id")
    stu_chunks.create_index([("metadata.student_id", pymongo.ASCENDING)], name="idx_stu_metadata_student_id")
    stu_chunks.create_index([("metadata.scope", pymongo.ASCENDING)], name="idx_stu_metadata_scope")
    stu_chunks.create_index([("metadata.created_at", pymongo.DESCENDING)], name="idx_stu_metadata_created_at")
    stu_chunks.create_index([("metadata.chunk_index", pymongo.ASCENDING)], name="idx_stu_metadata_chunk_index")

    chat_hist = db[settings.CHAT_COLLECTION]
    chat_hist.create_index(
        [("session_id", pymongo.ASCENDING), ("timestamp", pymongo.ASCENDING)],
        name="idx_session_timestamp",
    )

    sessions = db["chat_sessions"]
    sessions.create_index([("session_id", pymongo.ASCENDING)], unique=True, name="idx_sessions_id")
    sessions.create_index([("is_deleted", pymongo.ASCENDING)], name="idx_sessions_is_deleted")
    sessions.create_index([("student_id", pymongo.ASCENDING)], name="idx_sessions_student_id")
    sessions.create_index(
        [("is_pinned", pymongo.DESCENDING), ("updated_at", pymongo.DESCENDING)],
        name="idx_sessions_pinned_updated",
    )

    students = db["students"]
    students.create_index([("student_id", pymongo.ASCENDING)], unique=True, name="idx_students_student_id")
    students.create_index([("role", pymongo.ASCENDING)], name="idx_students_role")
    students.create_index([("last_active", pymongo.DESCENDING)], name="idx_students_last_active")

    configs = db["system_configs"]
    configs.create_index([("config_id", pymongo.ASCENDING)], unique=True, name="idx_configs_config_id")
    configs.replace_one(
        {"config_id": "ntu_gpa_config"},
        get_default_gpa_config().model_dump(),
        upsert=True,
    )

    splitter = RegExTextSplitter(chunk_size=800, chunk_overlap=100)
    sample_dir = BACKEND_DIR / "data_sample"
    for spec in SEED_SPECS:
        sample_path = sample_dir / spec["filename"]
        if not sample_path.exists():
            continue
        shutil.copy2(sample_path, storage_dir / f"{spec['doc_id']}.txt")
        raw_text = sample_path.read_text(encoding="utf-8")
        chunks = splitter.split_document(
            text=raw_text,
            doc_id=spec["doc_id"],
            filename=spec["filename"],
            base_title=spec["title"],
            scope="official",
        )
        chunk_docs = []
        for chunk in chunks:
            doc_dict = chunk.model_dump()
            doc_dict["embedding"] = generate_pseudo_embedding(chunk.text)
            doc_dict["metadata"]["scope"] = "official"
            doc_dict["metadata"]["category"] = spec["category"]
            doc_dict["metadata"]["created_at"] = datetime.now(timezone.utc)
            chunk_docs.append(doc_dict)
        if chunk_docs:
            doc_chunks.insert_many(chunk_docs)


@pytest.fixture(scope="session", autouse=True)
def isolated_test_env(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[Dict[str, Path], None, None]:
    """Isolate MongoDB database and storage directories for the entire test session."""
    assert TEST_DB_NAME != "ntu_edubot_db", "Safety fuse: tests must never target production DB!"

    tmp_storage = tmp_path_factory.mktemp("ntu_data_storage")
    tmp_upload = tmp_path_factory.mktemp("ntu_data_temp")
    tmp_otel_file = tmp_path_factory.mktemp("ntu_otel") / "otel_traces.jsonl"
    tmp_log_file = tmp_path_factory.mktemp("ntu_logs") / "ntu_edubot_test.log"

    orig_db_name = settings.DB_NAME
    orig_storage = settings.DATA_STORAGE_DIR
    orig_upload = settings.UPLOAD_DIR
    orig_otel_file = settings.OTEL_TRACE_FILE
    orig_log_file_env = os.environ.get("NTU_LOG_FILE")

    settings.DB_NAME = TEST_DB_NAME
    settings.DATA_STORAGE_DIR = tmp_storage
    settings.UPLOAD_DIR = tmp_upload
    settings.OTEL_TRACE_FILE = str(tmp_otel_file)
    os.environ["NTU_LOG_FILE"] = str(tmp_log_file)
    setup_logging(log_file=str(tmp_log_file), level="DEBUG" if settings.DEBUG else "INFO")
    init_telemetry(trace_file=tmp_otel_file, force_reinit=True)
    if hasattr(settings, "ADMIN_PIN"):
        settings.ADMIN_PIN = TEST_ADMIN_PIN
    if hasattr(settings, "ADMIN_TOKEN_SECRET"):
        settings.ADMIN_TOKEN_SECRET = TEST_ADMIN_SECRET
    if hasattr(settings, "STUDENT_DEFAULT_PIN"):
        settings.STUDENT_DEFAULT_PIN = TEST_STUDENT_DEFAULT_PIN
    if hasattr(settings, "GUARDRAIL_LLM_JUDGE_ENABLED"):
        settings.GUARDRAIL_LLM_JUDGE_ENABLED = False

    import app.api.v1.document as doc_module
    import app.services.rag.rag_pipeline as rag_module

    rag_module = sys.modules["app.services.rag.rag_pipeline"]

    orig_doc_storage = getattr(doc_module, "DATA_STORAGE_DIR", None)
    orig_rag_storage = getattr(rag_module, "DATA_STORAGE_DIR", None)
    if orig_doc_storage is not None:
        doc_module.DATA_STORAGE_DIR = tmp_storage
    if orig_rag_storage is not None:
        rag_module.DATA_STORAGE_DIR = tmp_storage

    mongo_manager.client = None
    mongo_manager.db = None

    sync_client = pymongo.MongoClient(settings.MONGODB_URI, serverSelectionTimeoutMS=5000)
    sync_client.drop_database(TEST_DB_NAME)
    db = sync_client[TEST_DB_NAME]
    _seed_isolated_database(db, tmp_storage)

    try:
        yield {"storage": tmp_storage, "upload": tmp_upload}
    finally:
        if mongo_manager.client is not None:
            try:
                mongo_manager.client.close()
            except Exception:
                pass
        mongo_manager.client = None
        mongo_manager.db = None

        sync_client.drop_database(TEST_DB_NAME)
        sync_client.close()

        settings.DB_NAME = orig_db_name
        settings.DATA_STORAGE_DIR = orig_storage
        settings.UPLOAD_DIR = orig_upload
        settings.OTEL_TRACE_FILE = orig_otel_file
        if orig_log_file_env is None:
            os.environ.pop("NTU_LOG_FILE", None)
        else:
            os.environ["NTU_LOG_FILE"] = orig_log_file_env
        shutdown_telemetry()
        if orig_doc_storage is not None:
            doc_module.DATA_STORAGE_DIR = orig_doc_storage
        if orig_rag_storage is not None:
            rag_module.DATA_STORAGE_DIR = orig_rag_storage


@pytest.fixture(scope="session")
def test_db(isolated_test_env: Dict[str, Path]) -> Generator[pymongo.database.Database, None, None]:
    """Return a synchronous PyMongo Database handle bound strictly to the test database."""
    sync_client = pymongo.MongoClient(settings.MONGODB_URI, serverSelectionTimeoutMS=5000)
    db = sync_client[TEST_DB_NAME]
    assert db.name == TEST_DB_NAME and db.name != "ntu_edubot_db"
    try:
        yield db
    finally:
        sync_client.close()


@pytest.fixture(scope="session")
def test_storage_dir(isolated_test_env: Dict[str, Path]) -> Path:
    """Return the temporary DATA_STORAGE_DIR path used during tests."""
    return isolated_test_env["storage"]


@pytest.fixture(scope="session")
def client(isolated_test_env: Dict[str, Path]) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient running full lifespan inside the isolated test environment."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def admin_headers(client: TestClient) -> Dict[str, str]:
    """Authenticate as Admin using TEST_ADMIN_PIN and return Authorization headers."""
    resp = client.post("/api/v1/auth/admin-login", json={"pin": TEST_ADMIN_PIN})
    assert resp.status_code == 200, f"Admin login failed: {resp.status_code} {resp.text}"
    token = resp.json().get("access_token")
    assert token, "Expected access_token in /api/v1/auth/admin-login response"
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


def make_student_headers(student_id: str) -> Dict[str, str]:
    """Mint a valid HMAC-SHA256 Bearer Authorization header for the given student_id."""
    token = create_student_token(student_id)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def student_headers() -> Dict[str, str]:
    """Default signed Authorization header for demo student '22110001'."""
    return make_student_headers("22110001")


@pytest.fixture(scope="session")
def student_headers_factory() -> Callable[[str], Dict[str, str]]:
    """Factory fixture returning signed student Bearer headers for arbitrary student IDs."""
    return make_student_headers


@pytest.fixture(autouse=True)
def reset_rate_limiters_per_test() -> Generator[None, None, None]:
    """Reset sliding-window rate limiters before and after every test."""
    from app.api.v1.auth import reset_login_rate_limiter
    from app.api.v1.voice import reset_voice_rate_limiter

    reset_login_rate_limiter()
    reset_voice_rate_limiter()
    try:
        yield
    finally:
        reset_login_rate_limiter()
        reset_voice_rate_limiter()
