"""Setup and verify local MongoDB instance for NTU EduBot."""
import sys
import re
from datetime import datetime, timezone
from pathlib import Path
import pymongo
from pymongo import MongoClient

# Configure UTF-8 output for Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Add backend directory to sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

try:
    from app.core.config import settings
    MONGO_URI = settings.MONGODB_URI or "mongodb://localhost:27017"
    DB_NAME = settings.DB_NAME or "ntu_edubot_db"
except Exception:
    MONGO_URI = "mongodb://localhost:27017"
    DB_NAME = "ntu_edubot_db"

VECTOR_COLLECTION = "document_chunks"
STUDENT_VECTOR_COLLECTION = "student_chunks"
CHAT_COLLECTION = "chat_histories"
SESSIONS_COLLECTION = "chat_sessions"
STUDENTS_COLLECTION = "students"
SYSTEM_CONFIGS_COLLECTION = "system_configs"


def setup_local_mongodb():
    """Connect to local MongoDB, initialize 6 collections, create indexes, and isolate student chunks."""
    print("=" * 65)
    print("NTU EduBot - Khởi tạo Cơ sở dữ liệu MongoDB Local (6 Collections)")
    print("=" * 65)
    print(f"[*] Đang kết nối tới: {MONGO_URI}...")

    try:
        client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=4000)
        client.admin.command("ping")
        print("[✓] Kết nối tới MongoDB Local thành công!")
    except Exception as exc:
        print(f"[✗] Không thể kết nối tới MongoDB tại {MONGO_URI}.")
        print(f"    Chi tiết lỗi: {exc}")
        print("    Vui lòng đảm bảo MongoDB Server/Compass Service đang chạy.")
        sys.exit(1)

    db = client[DB_NAME]
    existing_collections = db.list_collection_names()
    print(f"[*] Database: '{DB_NAME}'")

    # 1. Initialize document_chunks collection (Official Regulations ONLY)
    if VECTOR_COLLECTION not in existing_collections:
        db.create_collection(VECTOR_COLLECTION)
        print(f"[+] Đã tạo collection: '{VECTOR_COLLECTION}'")
    else:
        print(f"[i] Collection '{VECTOR_COLLECTION}' đã tồn tại.")

    chunks_coll = db[VECTOR_COLLECTION]
    chunks_coll.create_index([("metadata.doc_id", pymongo.ASCENDING)], name="idx_metadata_doc_id")
    chunks_coll.create_index([("chunk_id", pymongo.ASCENDING)], unique=True, name="idx_chunk_id")
    chunks_coll.create_index([("metadata.scope", pymongo.ASCENDING)], name="idx_metadata_scope")
    chunks_coll.create_index([("metadata.category", pymongo.ASCENDING)], name="idx_metadata_category")
    print(f"[✓] Đã thiết lập Index cho '{VECTOR_COLLECTION}' (100% Quy chế Nhà trường).")

    # 2. Initialize student_chunks collection (Student Personal Documents ONLY)
    if STUDENT_VECTOR_COLLECTION not in existing_collections:
        db.create_collection(STUDENT_VECTOR_COLLECTION)
        print(f"[+] Đã tạo collection: '{STUDENT_VECTOR_COLLECTION}'")
    else:
        print(f"[i] Collection '{STUDENT_VECTOR_COLLECTION}' đã tồn tại.")

    student_chunks_coll = db[STUDENT_VECTOR_COLLECTION]
    student_chunks_coll.create_index([("metadata.doc_id", pymongo.ASCENDING)], name="idx_stu_metadata_doc_id")
    student_chunks_coll.create_index([("chunk_id", pymongo.ASCENDING)], unique=True, name="idx_stu_chunk_id")
    student_chunks_coll.create_index([("metadata.student_id", pymongo.ASCENDING)], name="idx_stu_metadata_student_id")
    student_chunks_coll.create_index([("metadata.scope", pymongo.ASCENDING)], name="idx_stu_metadata_scope")
    student_chunks_coll.create_index([("metadata.created_at", pymongo.DESCENDING)], name="idx_stu_metadata_created_at")
    student_chunks_coll.create_index([("metadata.chunk_index", pymongo.ASCENDING)], name="idx_stu_metadata_chunk_index")
    print(f"[✓] Đã thiết lập Index cho '{STUDENT_VECTOR_COLLECTION}' (Tài liệu cá nhân Sinh viên).")

    # 3. Data Migration & Cleanup: Ensure strict separation between official and student collections
    protected_seed_ids = ["ntu_quy_che_2026", "ntu_dlib_guide_2026", "ntu_datn_2026"]
    official_in_student = list(student_chunks_coll.find({
        "$or": [
            {"metadata.doc_id": {"$in": protected_seed_ids}},
            {"metadata.filename": {"$regex": "quy_che_dao_tao_ntu|quy_dinh_dlib|quy_dinh_datn", "$options": "i"}},
            {"metadata.title": {"$regex": "Quy chế Đào tạo|Thư viện số DLib|Thực tập Tốt nghiệp|Đồ án", "$options": "i"}},
        ]
    }))
    if official_in_student:
        print(f"[*] Chuyển {len(official_in_student)} chunks Quy chế Nhà trường về '{VECTOR_COLLECTION}'...")
        for odoc in official_in_student:
            cid = odoc.get("chunk_id")
            odoc.setdefault("metadata", {})
            odoc["metadata"]["scope"] = "official"
            if "student_id" in odoc["metadata"]:
                del odoc["metadata"]["student_id"]
            chunks_coll.replace_one({"chunk_id": cid}, odoc, upsert=True)
            student_chunks_coll.delete_one({"chunk_id": cid})
        print(f"[✓] Đã khôi phục {len(official_in_student)} chunks Quy chế Nhà trường vào '{VECTOR_COLLECTION}'.")

    # Move explicitly student-scoped chunks from document_chunks to student_chunks (preserving Admin-uploaded official docs)
    student_filter = {
        "$and": [
            {"metadata.doc_id": {"$nin": protected_seed_ids}},
            {
                "$or": [
                    {"metadata.scope": "student"},
                    {"metadata.student_id": {"$exists": True, "$ne": None, "$ne": ""}},
                ]
            },
        ]
    }
    student_docs = list(chunks_coll.find(student_filter))
    if student_docs:
        print(f"[*] Phát hiện {len(student_docs)} chunks tài liệu sinh viên trong '{VECTOR_COLLECTION}'. Đang chuyển giao...")
        migrated_ids = []
        for sdoc in student_docs:
            cid = sdoc.get("chunk_id")
            sdoc.setdefault("metadata", {})
            sdoc["metadata"]["scope"] = "student"
            student_chunks_coll.replace_one({"chunk_id": cid}, sdoc, upsert=True)
            migrated_ids.append(cid)

        del_res = chunks_coll.delete_many({"chunk_id": {"$in": migrated_ids}})
        print(f"[✓] Đã tách biệt thành công {del_res.deleted_count} chunks sinh viên sang '{STUDENT_VECTOR_COLLECTION}'.")
    else:
        print(f"[i] '{VECTOR_COLLECTION}' đã sạch sẽ, 100% là quy chế chính thức của Nhà trường.")

    # Purge any remaining junk/placeholder records in both collections
    junk_filter = {
        "$or": [
            {"chunk_id": {"$regex": r"__init|placeholder|fake|dummy|test_chunk", "$options": "i"}},
            {"metadata.doc_id": {"$regex": r"__init|placeholder|fake|dummy|test_doc", "$options": "i"}},
            {"metadata.filename": {"$regex": r"init_system|placeholder|fake|dummy", "$options": "i"}},
            {"text": {"$regex": r"System Initialization Marker|Bản ghi khởi tạo", "$options": "i"}},
        ]
    }
    del_doc_junk = chunks_coll.delete_many(junk_filter)
    if del_doc_junk.deleted_count > 0:
        print(f"[✓] Đã xóa {del_doc_junk.deleted_count} bản ghi rác trong '{VECTOR_COLLECTION}'.")

    del_stu_junk = student_chunks_coll.delete_many(junk_filter)
    if del_stu_junk.deleted_count > 0:
        print(f"[✓] Đã xóa {del_stu_junk.deleted_count} bản ghi rác trong '{STUDENT_VECTOR_COLLECTION}'.")

    # Ensure all remaining docs in document_chunks have scope='official' and no student_id
    chunks_coll.update_many(
        {},
        {"$set": {"metadata.scope": "official"}, "$unset": {"metadata.student_id": ""}}
    )

    # 4. Initialize chat_histories collection
    if CHAT_COLLECTION not in existing_collections:
        db.create_collection(CHAT_COLLECTION)
        print(f"[+] Đã tạo collection: '{CHAT_COLLECTION}'")
    else:
        print(f"[i] Collection '{CHAT_COLLECTION}' đã tồn tại.")

    chat_coll = db[CHAT_COLLECTION]
    chat_coll.create_index([("session_id", pymongo.ASCENDING)], name="idx_session_id")
    chat_coll.create_index(
        [("session_id", pymongo.ASCENDING), ("timestamp", pymongo.ASCENDING)],
        name="idx_session_timestamp",
    )
    print(f"[✓] Đã thiết lập Index cho '{CHAT_COLLECTION}': 'session_id' và compound 'session_id + timestamp'.")

    # 5. Initialize chat_sessions collection
    if SESSIONS_COLLECTION not in existing_collections:
        db.create_collection(SESSIONS_COLLECTION)
        print(f"[+] Đã tạo collection: '{SESSIONS_COLLECTION}'")
    else:
        print(f"[i] Collection '{SESSIONS_COLLECTION}' đã tồn tại.")

    sessions_coll = db[SESSIONS_COLLECTION]
    sessions_coll.create_index([("session_id", pymongo.ASCENDING)], unique=True, name="idx_sessions_id")
    sessions_coll.create_index([("is_deleted", pymongo.ASCENDING)], name="idx_sessions_is_deleted")
    sessions_coll.create_index([("student_id", pymongo.ASCENDING)], name="idx_sessions_student_id")
    sessions_coll.create_index(
        [("is_pinned", pymongo.DESCENDING), ("updated_at", pymongo.DESCENDING)],
        name="idx_sessions_pinned_updated",
    )
    print(f"[✓] Đã thiết lập Index cho '{SESSIONS_COLLECTION}': session_id (unique), is_deleted, student_id.")

    # 6. Initialize students collection
    if STUDENTS_COLLECTION not in existing_collections:
        db.create_collection(STUDENTS_COLLECTION)
        print(f"[+] Đã tạo collection: '{STUDENTS_COLLECTION}'")
    else:
        print(f"[i] Collection '{STUDENTS_COLLECTION}' đã tồn tại.")

    students_coll = db[STUDENTS_COLLECTION]
    students_coll.create_index([("student_id", pymongo.ASCENDING)], unique=True, name="idx_students_student_id")
    students_coll.create_index([("role", pymongo.ASCENDING)], name="idx_students_role")
    students_coll.create_index([("last_active", pymongo.DESCENDING)], name="idx_students_last_active")
    print(f"[✓] Đã thiết lập Unique Index cho '{STUDENTS_COLLECTION}': 'student_id' (unique), role, last_active.")

    # 7. Initialize system_configs collection (NTU GPA & Scholarship Calculation Rules)
    if SYSTEM_CONFIGS_COLLECTION not in existing_collections:
        db.create_collection(SYSTEM_CONFIGS_COLLECTION)
        print(f"[+] Đã tạo collection: '{SYSTEM_CONFIGS_COLLECTION}'")
    else:
        print(f"[i] Collection '{SYSTEM_CONFIGS_COLLECTION}' đã tồn tại.")

    configs_coll = db[SYSTEM_CONFIGS_COLLECTION]
    configs_coll.create_index([("config_id", pymongo.ASCENDING)], unique=True, name="idx_configs_config_id")
    print(f"[✓] Đã thiết lập Unique Index cho '{SYSTEM_CONFIGS_COLLECTION}': 'config_id' (unique).")

    # Upsert default ntu_gpa_config if not present
    existing_gpa_cfg = configs_coll.find_one({"config_id": "ntu_gpa_config"})
    if not existing_gpa_cfg:
        default_cfg = {
            "config_id": "ntu_gpa_config",
            "process_weight": 40,
            "final_weight": 60,
            "grade_scale": [
                {"grade": "A", "min_score10": 8.5, "max_score10": 10.0, "gpa4": 4.0, "label": "Giỏi / Xuất sắc"},
                {"grade": "B+", "min_score10": 8.0, "max_score10": 8.4, "gpa4": 3.5, "label": "Khá giỏi"},
                {"grade": "B", "min_score10": 7.0, "max_score10": 7.9, "gpa4": 3.0, "label": "Khá"},
                {"grade": "C+", "min_score10": 6.5, "max_score10": 6.9, "gpa4": 2.5, "label": "Trung bình khá"},
                {"grade": "C", "min_score10": 5.5, "max_score10": 6.4, "gpa4": 2.0, "label": "Trung bình"},
                {"grade": "D+", "min_score10": 5.0, "max_score10": 5.4, "gpa4": 1.5, "label": "Trung bình yếu"},
                {"grade": "D", "min_score10": 4.0, "max_score10": 4.9, "gpa4": 1.0, "label": "Yếu (Đạt)"},
                {"grade": "F", "min_score10": 0.0, "max_score10": 3.9, "gpa4": 0.0, "label": "Kém (Học lại)"},
            ],
            "scholarship_rules": {
                "min_credits": 15,
                "xuat_sac_gpa": 3.60,
                "xuat_sac_drl": 90,
                "xuat_sac_reward": "120% học phí",
                "gioi_gpa": 3.20,
                "gioi_drl": 80,
                "gioi_reward": "100% học phí",
                "kha_gpa": 2.50,
                "kha_drl": 80,
                "kha_reward": "80% học phí",
                "trung_binh_gpa": 2.00,
                "warning_gpa_sem1": 0.80,
                "warning_gpa_next": 1.00,
                "warning_max_f_credits": 24,
            },
            "datn_deadline": "2026-12-28",
            "datn_warn_days": 30,
            "gpa_warning_threshold": 2.00,
            "gpa_datn_min": 2.00,
            "updated_at": datetime.now(timezone.utc),
        }
        configs_coll.insert_one(default_cfg)
        print("[✓] Đã khởi tạo cấu hình công thức GPA & Học bổng mặc định ('ntu_gpa_config').")
    else:
        print("[i] Cấu hình công thức GPA & Học bổng ('ntu_gpa_config') đã sẵn sàng.")

    official_chunks_count = chunks_coll.count_documents({})
    student_chunks_count = student_chunks_coll.count_documents({})
    chat_histories_count = chat_coll.count_documents({})
    chat_sessions_count = sessions_coll.count_documents({})
    students_count = students_coll.count_documents({})
    system_configs_count = configs_coll.count_documents({})

    print("\n" + "=" * 65)
    print("HOÀN TẤT THIẾT LẬP MONGODB LOCAL (6 COLLECTIONS CHUẨN) CHO NTU EDUBOT!")
    print(f"Cơ sở dữ liệu:                  {DB_NAME}")
    print(f"1. Quy chế Nhà trường:          {official_chunks_count} chunks ({VECTOR_COLLECTION})")
    print(f"2. Tài liệu cá nhân Sinh viên:  {student_chunks_count} chunks ({STUDENT_VECTOR_COLLECTION})")
    print(f"3. Lịch sử tin nhắn:            {chat_histories_count} tin ({CHAT_COLLECTION})")
    print(f"4. Quản lý phiên hội thoại:     {chat_sessions_count} phiên ({SESSIONS_COLLECTION})")
    print(f"5. Hồ sơ định danh sinh viên:   {students_count} sinh viên ({STUDENTS_COLLECTION})")
    print(f"6. Cấu hình GPA & Học bổng:     {system_configs_count} cấu hình ({SYSTEM_CONFIGS_COLLECTION})")
    print("Mở MongoDB Compass và làm mới (Refresh) để xem đầy đủ 6 collections.")
    print("=" * 65)


if __name__ == "__main__":
    setup_local_mongodb()
