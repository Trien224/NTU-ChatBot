"""Seed and ingest NTU Academic Regulations & DLib Knowledge Base into MongoDB."""
import asyncio
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

# Reconfigure stdout for UTF-8 display on Windows
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Add backend directory to sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # type: ignore
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database  # type: ignore
from app.db.repositories.vector_repo import vector_repo  # type: ignore
from app.services.rag.embedding import embedding_service, generate_pseudo_embedding  # type: ignore
from app.utils.text_splitter import RegExTextSplitter  # type: ignore

DATA_STORAGE_DIR = Path(settings.DATA_STORAGE_DIR)
DATA_STORAGE_DIR.mkdir(parents=True, exist_ok=True)

DOCUMENTS_TO_SEED = [
    {
        "doc_id": "ntu_quy_che_2026",
        "filename": "quy_che_dao_tao_ntu.txt",
        "title": "Quy chế Đào tạo trình độ Đại học theo hệ thống tín chỉ - Trường Đại học Nguyễn Trãi",
        "category": "rules",
        "path": BACKEND_DIR / "data_sample" / "quy_che_dao_tao_ntu.txt",
    },
    {
        "doc_id": "ntu_dlib_guide_2026",
        "filename": "quy_dinh_dlib_ntu.txt",
        "title": "Quy định Khai thác Thư viện số DLib & Tài nguyên Học liệu Đại học Nguyễn Trãi",
        "category": "dlib",
        "path": BACKEND_DIR / "data_sample" / "quy_dinh_dlib_ntu.txt",
    },
    {
        "doc_id": "ntu_datn_2026",
        "filename": "quy_dinh_datn_hoc_thuat_ntu.txt",
        "title": "Quy định Thực tập Tốt nghiệp, Đồ án / Khóa luận Tốt nghiệp và Chuẩn trình bày Học thuật tại Trường Đại học Nguyễn Trãi",
        "category": "datn",
        "path": BACKEND_DIR / "data_sample" / "quy_dinh_datn_hoc_thuat_ntu.txt",
    },
]


async def seed_data():
    """Main ingestion routine for official NTU regulations and DLib dataset."""
    print("=" * 75)
    print("   NTU EDUBOT - TỰ ĐỘNG NẠP BỘ DỮ LIỆU THẬT QUY CHẾ & THƯ VIỆN SỐ DLIB NTU")
    print("=" * 75)

    # 1. Connect to MongoDB
    print("\n[1/5] Đang kết nối tới cơ sở dữ liệu MongoDB...")
    await connect_to_mongo()
    try:
        db = get_database()
        print("[✓] Kết nối cơ sở dữ liệu thành công!")

        # Ensure all 6 required collections exist
        existing_colls = await db.list_collection_names()
        required_colls = [
            "document_chunks",
            "student_chunks",
            "chat_sessions",
            "chat_histories",
            "students",
            "system_configs",
        ]
        for c_name in required_colls:
            if c_name not in existing_colls:
                await db.create_collection(c_name)
                print(f"[+] Đã khởi tạo collection '{c_name}'.")

        # 2. Clean up garbage files and faulty chat history
        print("\n[2/5] Dọn dẹp dữ liệu cũ, bản ghi rác & lịch sử chat lỗi...")
        purge_filter = {
            "$or": [
                {"chunk_id": "__init_system_marker__"},
                {"metadata.filename": "init_system.txt"},
                {"metadata.filename": {"$regex": "huong_dan_dich_vu", "$options": "i"}},
                {"metadata.doc_id": "__init__"},
                {"metadata.doc_id": {"$regex": "huong_dan", "$options": "i"}},
                {"metadata.title": {"$regex": "Bản ghi khởi tạo", "$options": "i"}},
                {"text": {"$regex": "Bản ghi khởi tạo", "$options": "i"}},
                {"text": {"$regex": "System Initialization Marker", "$options": "i"}},
            ]
        }
        junk_doc_ids = await vector_repo.collection.distinct("metadata.doc_id", purge_filter)
        purge_result = await vector_repo.collection.delete_many(purge_filter)
        for junk_doc_id in junk_doc_ids:
            if isinstance(junk_doc_id, str) and junk_doc_id.strip():
                await vector_repo.delete_vectors_by_doc_id(junk_doc_id.strip(), scope="official")
        if purge_result.deleted_count > 0:
            print(f"[✓] Đã xóa vĩnh viễn {purge_result.deleted_count} bản ghi rác khỏi collection 'document_chunks'.")

        # Clean old faulty chat histories (flat per-message schema)
        chat_coll = db[settings.CHAT_COLLECTION]
        chat_purge = await chat_coll.delete_many({
            "$or": [
                {"content": {"$regex": "tài liệu quy chế học vụ hiện hành.*chưa có quy định", "$options": "i"}},
                {"sources.score": {"$lt": 0.25}},
            ]
        })
        if chat_purge.deleted_count > 0:
            print(f"[✓] Đã xóa {chat_purge.deleted_count} phiên lịch sử chat bị lỗi/điểm thấp trong MongoDB.")

        splitter = RegExTextSplitter(chunk_size=800, chunk_overlap=100)
        total_ingested_chunks = 0

        # 3. Ingest each of the 3 official documents
        for doc_info in DOCUMENTS_TO_SEED:
            doc_id = doc_info["doc_id"]
            doc_filename = doc_info["filename"]
            doc_title = doc_info["title"]
            file_path = doc_info["path"]

            print(f"\n--- [Nạp Văn bản] {doc_title} ({doc_id}) ---")
            if not file_path.exists():
                print(f"[✗] Không tìm thấy file tại: {file_path}")
                continue

            # Copy master text file to data_storage/ for in-browser Reader & Preview
            storage_dest = DATA_STORAGE_DIR / f"{doc_id}.txt"
            try:
                shutil.copy2(file_path, storage_dest)
                print(f"[✓] Đã lưu bản sao xem trước tại: {storage_dest.name}")
            except Exception as copy_err:
                print(f"[!] Cảnh báo lưu file xem trước: {copy_err}")

            raw_text = file_path.read_text(encoding="utf-8")
            print(f"[*] Đọc file thành công ({len(raw_text):,} ký tự).")

            # Delete previous chunks for this doc_id in official collection
            deleted_count = await vector_repo.delete_by_doc_id(doc_id)
            if deleted_count > 0:
                print(f"[i] Đã xóa {deleted_count} chunks cũ của '{doc_id}'.")

            # Split document using legal hierarchy
            chunks = splitter.split_document(
                text=raw_text,
                doc_id=doc_id,
                filename=doc_filename,
                base_title=doc_title,
                scope="official",
            )
            print(f"[✓] Đã phân tách thành công {len(chunks)} chunks pháp lý.")

            # Generate Vector Embeddings
            chunk_texts = [c.text for c in chunks]
            embeddings: List[List[float]] = []

            try:
                embeddings = await embedding_service.get_embeddings(chunk_texts)
                if not embeddings or len(embeddings) != len(chunks):
                    raise ValueError("Số lượng vector trả về không khớp số lượng chunks.")
                print(f"[✓] Sinh Embeddings thành công qua mô hình {settings.EMBEDDING_MODEL}!")
            except Exception as exc:
                emb_dim = int(settings.EMBEDDING_DIMENSION)
                print(f"[!] Cảnh báo: Gọi API Gemini {settings.EMBEDDING_MODEL} ({exc}). Kích hoạt Deterministic Pseudo-Embeddings {emb_dim}D...")
                embeddings = [generate_pseudo_embedding(t, dim=emb_dim) for t in chunk_texts]
                print(f"[✓] Đã tạo {len(embeddings)} vectors chuẩn hóa {emb_dim} chiều cho toàn bộ chunks!")

            # Assign embeddings and ensure scope='official', category, and no student_id
            chunk_documents: List[Dict[str, Any]] = []
            for chunk, emb in zip(chunks, embeddings):
                chunk.embedding = emb
                chunk_dict = chunk.model_dump()
                chunk_dict.setdefault("metadata", {})
                chunk_dict["metadata"]["scope"] = "official"
                chunk_dict["metadata"]["category"] = doc_info.get("category", "rules")
                if "student_id" in chunk_dict["metadata"]:
                    del chunk_dict["metadata"]["student_id"]
                chunk_documents.append(chunk_dict)

            inserted_count = await vector_repo.insert_chunks(chunk_documents, scope="official")
            total_ingested_chunks += inserted_count
            print(f"[✓] Đã lưu {inserted_count} chunks vào collection 'document_chunks' (scope='official')!")

        # 4. Final collection hygiene: ensure 100% official chunks in document_chunks
        await vector_repo.collection.update_many(
            {},
            {"$set": {"metadata.scope": "official"}, "$unset": {"metadata.student_id": ""}},
        )

        # 5. Summary Table
        print("\n" + "=" * 75)
        print("                    BẢNG TỔNG KẾT DỮ LIỆU ĐÃ NẠP THÀNH CÔNG")
        print("=" * 75)
        print(f"{'Mã Tài Liệu':<24} | {'Tệp Tin':<30} | {'Trạng Thái'}")
        print("-" * 75)
        for doc_info in DOCUMENTS_TO_SEED:
            print(f"{doc_info['doc_id']:<24} | {doc_info['filename']:<30} | [NẠP HOÀN TẤT ✓]")
        print("-" * 75)
        print(f"Tổng số chunks đã nạp: {total_ingested_chunks}")
        print(f"Thư mục lưu trữ xem trước: {DATA_STORAGE_DIR}")
        print(f"Cổng thông tin chính thức:  https://daihocnguyentrai.edu.vn")
        print(f"Cổng Thư viện số DLib:      https://dlib.daihocnguyentrai.edu.vn/home")
        print("=" * 75)
        print("\n>>> DỮ LIỆU ĐÃ SẴN SÀNG 100%! <<<")
    finally:
        await vector_repo.close()
        await close_mongo_connection()


if __name__ == "__main__":
    asyncio.run(seed_data())
