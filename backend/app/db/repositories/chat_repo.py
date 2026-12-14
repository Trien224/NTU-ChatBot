"""Repository handling persistence, CRUD lifecycle, and analytics for chat conversations and sessions in MongoDB.

Manages chat session lifecycle:
- Creation (explicit or auto-created on first message)
- Smart automated title generation from user queries and uploaded documents
- Chronological message history tracking
- Session pinning (is_pinned) with top priority sorting
- 30-day soft deletion (Trash) with auto-purge and recovery
- System administration metrics (AdminStatsResponse) for Admin portal
"""
import asyncio
import hmac
import logging
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from motor.motor_asyncio import AsyncIOMotorCollection
from app.core.config import settings
from app.core.security import hash_student_pin, verify_student_pin
from app.db.mongodb import get_database
from app.models.chat_model import (
    AdminStatsResponse,
    ChatMessage,
    GpaConfigModel,
    GradeScaleItem,
    ScholarshipRules,
    SessionMeta,
    SessionMetadata,
    StudentModel,
)

logger = logging.getLogger(__name__)


def get_default_gpa_config() -> GpaConfigModel:
    """Generate default NTU Academic Regulation GPA and scholarship configuration."""
    return GpaConfigModel(
        config_id="ntu_gpa_config",
        process_weight=40,
        final_weight=60,
        grade_scale=[
            GradeScaleItem(grade="A", min_score10=8.5, max_score10=10.0, gpa4=4.0, label="Giỏi / Xuất sắc"),
            GradeScaleItem(grade="B+", min_score10=8.0, max_score10=8.4, gpa4=3.5, label="Khá giỏi"),
            GradeScaleItem(grade="B", min_score10=7.0, max_score10=7.9, gpa4=3.0, label="Khá"),
            GradeScaleItem(grade="C+", min_score10=6.5, max_score10=6.9, gpa4=2.5, label="Trung bình khá"),
            GradeScaleItem(grade="C", min_score10=5.5, max_score10=6.4, gpa4=2.0, label="Trung bình"),
            GradeScaleItem(grade="D+", min_score10=5.0, max_score10=5.4, gpa4=1.5, label="Trung bình yếu"),
            GradeScaleItem(grade="D", min_score10=4.0, max_score10=4.9, gpa4=1.0, label="Yếu (Đạt)"),
            GradeScaleItem(grade="F", min_score10=0.0, max_score10=3.9, gpa4=0.0, label="Kém (Học lại)"),
        ],
        scholarship_rules=ScholarshipRules(
            min_credits=15,
            xuat_sac_gpa=3.60,
            xuat_sac_drl=90,
            xuat_sac_reward="120% học phí",
            gioi_gpa=3.20,
            gioi_drl=80,
            gioi_reward="100% học phí",
            kha_gpa=2.50,
            kha_drl=80,
            kha_reward="80% học phí",
            trung_binh_gpa=2.00,
            warning_gpa_sem1=0.80,
            warning_gpa_next=1.00,
            warning_max_f_credits=24,
        ),
        datn_deadline="2026-06-15",
        datn_warn_days=30,
        gpa_warning_threshold=2.00,
        gpa_datn_min=2.00,
        updated_at=datetime.now(timezone.utc),
    )


class ChatRepository:
    """Repository handling persistence and retrieval of chat conversations and sessions in MongoDB."""

    @property
    def collection(self) -> AsyncIOMotorCollection:
        """Access the chat histories collection."""
        db = get_database()
        return db[settings.CHAT_COLLECTION]

    @property
    def sessions_collection(self) -> AsyncIOMotorCollection:
        """Access the chat sessions metadata collection."""
        db = get_database()
        return db.get_collection("chat_sessions")

    @property
    def students_collection(self) -> AsyncIOMotorCollection:
        """Access the students collection."""
        db = get_database()
        return db.get_collection("students")

    @property
    def system_configs_collection(self) -> AsyncIOMotorCollection:
        """Access the system configurations collection."""
        db = get_database()
        return db.get_collection("system_configs")

    # =========================================================================
    # SESSION CRUD OPERATIONS
    # =========================================================================

    async def create_session(
        self,
        session_id: str,
        student_id: Optional[str] = None,
        title: Optional[str] = None,
        is_pinned: bool = False,
    ) -> SessionMeta:
        """Create a new conversational session record in MongoDB.

        Args:
            session_id: Unique session identifier.
            student_id: Owner student identifier (MSSV).
            title: Display title for the session.
            is_pinned: Initial pinned status.

        Returns:
            SessionMeta: The created or existing session metadata.
        """
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        now = datetime.now(timezone.utc)

        existing = await self.sessions_collection.find_one({"session_id": session_id}, {"_id": 0})
        if existing:
            return SessionMeta(**existing)

        session_doc = {
            "session_id": session_id,
            "title": (title or "Cuộc trò chuyện mới").strip(),
            "is_pinned": bool(is_pinned),
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "student_id": clean_sid,
            "is_deleted": False,
            "deleted_at": None,
        }
        await self.sessions_collection.insert_one(session_doc)
        session_doc.pop("_id", None)
        logger.info("Created new chat session: %s (student: %s)", session_id, clean_sid)
        return SessionMeta(**session_doc)

    async def _resolve_active_doc_title(
        self,
        active_doc_ids: Optional[List[str]],
        student_id: Optional[str],
    ) -> Optional[str]:
        """Resolve an uploaded or official document title strictly scoped by student_id."""
        clean_doc_ids = [
            d.strip() for d in (active_doc_ids or []) if isinstance(d, str) and d.strip()
        ]
        if not clean_doc_ids:
            return None

        clean_sid = student_id.strip() if isinstance(student_id, str) and student_id.strip() else None
        try:
            db = get_database()
            doc_record: Optional[Dict[str, Any]] = None
            if clean_sid:
                doc_record = await db[settings.STUDENT_VECTOR_COLLECTION].find_one(
                    {
                        "metadata.doc_id": {"$in": clean_doc_ids},
                        "metadata.student_id": clean_sid,
                    },
                    {"metadata.title": 1, "metadata.filename": 1},
                )
            if not doc_record:
                doc_record = await db[settings.VECTOR_COLLECTION].find_one(
                    {
                        "metadata.doc_id": {"$in": clean_doc_ids},
                        "metadata.scope": {"$ne": "student"},
                    },
                    {"metadata.title": 1, "metadata.filename": 1},
                )
            if doc_record:
                meta = doc_record.get("metadata", doc_record)
                if isinstance(meta, dict):
                    return meta.get("title") or meta.get("filename")
        except Exception as doc_err:
            logger.debug("Could not resolve document title for session naming: %s", doc_err)
        return None

    async def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        sources: Optional[List[Dict[str, Any]]] = None,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        needs_human_review: bool = False,
        escalation_reason: Optional[str] = None,
        do_tin_cay: Optional[float] = None,
    ) -> bool:
        """Save a new chat message to history and update session metadata with smart auto-naming.

        Args:
            session_id: Conversation session identifier.
            role: Originator role ('user' or 'assistant').
            content: Message body.
            sources: Cited regulation sources.
            student_id: Optional student MSSV.
            active_doc_ids: Optional list of documents uploaded in current session.
            needs_human_review: Whether assistant response is flagged for Academic Office follow-up.
            escalation_reason: Short reason for Academic Office follow-up.
            do_tin_cay: Confidence score associated with assistant response.

        Returns:
            bool: True if persisted successfully.
        """
        try:
            clean_student_id = student_id.strip() if student_id and student_id.strip() else None
            existing_session = await self.sessions_collection.find_one({"session_id": session_id})
            if existing_session:
                raw_owner = existing_session.get("student_id")
                owner_sid = raw_owner.strip() if isinstance(raw_owner, str) and raw_owner.strip() else None
                if owner_sid and (not clean_student_id or owner_sid != clean_student_id):
                    logger.warning(
                        "Denied anonymous or cross-student save_message for session %s",
                        session_id,
                        extra={
                            "stage": "authz",
                            "event": "authz_save_message_denied",
                            "status": "error",
                            "meta": {
                                "session_id": session_id,
                                "caller_student_id": clean_student_id,
                            },
                        },
                    )
                    return False

            # Temporary chat isolation: never persist temporary or unauthenticated sessions
            if session_id.startswith("temp_") or not clean_student_id:
                logger.debug("Skipping message persistence for temporary or guest session %s", session_id)
                return False

            now = datetime.now(timezone.utc)

            document: Dict[str, Any] = {
                "session_id": session_id,
                "student_id": clean_student_id,
                "role": role,
                "content": content,
                "sources": sources or [],
                "timestamp": now,
            }
            if role == "assistant":
                document["needs_human_review"] = bool(needs_human_review)
                document["escalation_reason"] = (escalation_reason or "").strip()
                if do_tin_cay is not None:
                    document["do_tin_cay"] = float(do_tin_cay)
            result = await self.collection.insert_one(document)

            # Generate smart auto-title from query or uploaded document name
            clean_text = content.strip().replace("\n", " ")
            suggested_title = clean_text[:42] + ("..." if len(clean_text) > 42 else "")
            if not suggested_title:
                suggested_title = "Cuộc trò chuyện mới"

            doc_name = await self._resolve_active_doc_title(active_doc_ids, clean_student_id)

            if not doc_name and sources:
                for s in sources:
                    t = s.get("title") or s.get("doc_title") or s.get("filename")
                    if t and t not in ("Quy chế chuẩn NTU", "ntu_quy_che_2026"):
                        doc_name = t
                        break

            if doc_name:
                short_doc = str(doc_name)
                for ext in (".docx", ".doc", ".pdf", ".xlsx", ".csv", ".png", ".jpg", ".txt"):
                    if short_doc.lower().endswith(ext):
                        short_doc = short_doc[:-len(ext)]
                        break
                short_doc = short_doc.strip()[:24]

                generic_doc_keywords = [
                    "trong tài liệu trên", "trong tài liệu này", "trong tài liệu", "tài liệu trên", "tài liệu này",
                    "tóm tắt tài liệu", "tóm tắt file", "phân tích file", "phân tích tài liệu", "kiểm tra tài liệu",
                    "báo cáo này", "file này", "đối chiếu tài liệu", "nội dung file", "xem file", "tài liệu đính kèm"
                ]
                clean_q = clean_text
                for kw in generic_doc_keywords:
                    clean_q = re.sub(re.escape(kw), "", clean_q, flags=re.IGNORECASE).strip()
                clean_q = clean_q.strip(" :,-?.")[:28]
                if not clean_q or len(clean_q) < 3:
                    clean_q = "Phân tích & Đối chiếu"
                suggested_title = f"{short_doc} - {clean_q}"

            if not existing_session:
                await self.sessions_collection.insert_one({
                    "session_id": session_id,
                    "title": suggested_title if role == "user" else "Tư vấn Học vụ NTU",
                    "is_pinned": False,
                    "created_at": now,
                    "updated_at": now,
                    "message_count": 1,
                    "student_id": clean_student_id,
                    "is_deleted": False,
                    "deleted_at": None,
                })
            else:
                update_fields: Dict[str, Any] = {
                    "updated_at": now,
                    "is_deleted": False,
                    "deleted_at": None,
                }
                current_title = existing_session.get("title", "")
                should_update_title = False
                if current_title in ("Cuộc trò chuyện mới", "Tư vấn Học vụ NTU") and role == "user":
                    should_update_title = True
                elif doc_name and short_doc and (short_doc not in current_title):
                    if any(kw in current_title.lower() for kw in ("tài liệu", "file này", "báo cáo", "có những gì")):
                        should_update_title = True

                if should_update_title:
                    update_fields["title"] = suggested_title

                if clean_student_id and not existing_session.get("student_id"):
                    update_fields["student_id"] = clean_student_id

                await self.sessions_collection.update_one(
                    {"session_id": session_id},
                    {
                        "$set": update_fields,
                        "$inc": {"message_count": 1},
                    },
                )

            return bool(result.acknowledged)
        except Exception as exc:
            logger.error("Failed to save chat message for session %s: %s", session_id, exc, exc_info=True)
            return False

    async def get_history(self, session_id: str, limit: int = 50) -> List[ChatMessage]:
        """Fetch the most recent messages for a session in chronological order."""
        try:
            cursor = (
                self.collection.find({"session_id": session_id}, {"_id": 0})
                .sort("timestamp", -1)
                .limit(limit)
            )
            raw_docs = await cursor.to_list(length=limit)
            raw_docs.reverse()
            return [ChatMessage(**doc) for doc in raw_docs]
        except Exception as exc:
            logger.error("Failed to get chat history for session %s: %s", session_id, exc, exc_info=True)
            return []

    async def list_sessions(
        self,
        limit: int = 50,
        student_id: Optional[str] = None,
        status: str = "active",
    ) -> List[SessionMeta]:
        """List chat sessions with soft-delete filtering and pinning priority.

        Args:
            limit: Maximum count of sessions to return.
            student_id: Optional student MSSV filter. Returns [] for guests.
            status: Filter mode: 'active' (default), 'trash', or 'all'.

        Returns:
            List[SessionMeta]: Sorted sessions (pinned first, then updated_at descending).
        """
        try:
            clean_sid = student_id.strip() if student_id and student_id.strip() else None
            if not clean_sid:
                return []

            query_filter: Dict[str, Any] = {"student_id": clean_sid}
            clean_status = (status or "active").strip().lower()
            now_utc = datetime.now(timezone.utc)

            if clean_status == "trash":
                query_filter["is_deleted"] = True
                # Auto-purge sessions in trash > 30 days
                try:
                    cutoff_30d = now_utc - timedelta(days=30)
                    expired_filter: Dict[str, Any] = {"is_deleted": True, "deleted_at": {"$lt": cutoff_30d}, "student_id": clean_sid}
                    expired_docs = await self.sessions_collection.find(expired_filter, {"session_id": 1}).to_list(length=200)
                    if expired_docs:
                        exp_ids = [s["session_id"] for s in expired_docs if "session_id" in s]
                        if exp_ids:
                            await self.collection.delete_many({"session_id": {"$in": exp_ids}})
                            await self.sessions_collection.delete_many({"session_id": {"$in": exp_ids}})
                            logger.info("Purged %d expired trash sessions (>30 days) for %s", len(exp_ids), clean_sid)
                except Exception as exp_err:
                    logger.warning("Auto-purge trash notice: %s", exp_err)
            elif clean_status == "active":
                query_filter["is_deleted"] = {"$ne": True}

            cursor = (
                self.sessions_collection.find(query_filter, {"_id": 0})
                .sort([("is_pinned", -1), ("updated_at", -1)])
                .limit(limit)
            )
            docs = await cursor.to_list(length=limit)
            result_sessions: List[SessionMeta] = []
            for doc in docs:
                if clean_status == "trash" or doc.get("is_deleted"):
                    del_at = doc.get("deleted_at")
                    if del_at:
                        if getattr(del_at, "tzinfo", None) is None:
                            del_at = del_at.replace(tzinfo=timezone.utc)
                        elapsed_days = (now_utc - del_at).total_seconds() / 86400.0
                        doc["days_remaining"] = max(0, int(math.ceil(30 - elapsed_days)))
                    else:
                        doc["days_remaining"] = 30
                result_sessions.append(SessionMeta(**doc))
            return result_sessions
        except Exception as exc:
            logger.error("Failed to list chat sessions: %s", exc, exc_info=True)
            return []

    async def get_session(self, session_id: str) -> Optional[SessionMeta]:
        """Get metadata for a specific session."""
        try:
            doc = await self.sessions_collection.find_one({"session_id": session_id}, {"_id": 0})
            if doc:
                return SessionMeta(**doc)
            return None
        except Exception as exc:
            logger.error("Failed to get session metadata for %s: %s", session_id, exc)
            return None

    async def update_session(
        self,
        session_id: str,
        title: Optional[str] = None,
        is_pinned: Optional[bool] = None,
    ) -> Optional[SessionMeta]:
        """Update session title or pinned status if the session exists."""
        try:
            update_data: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
            if title is not None and title.strip():
                update_data["title"] = title.strip()
            if is_pinned is not None:
                update_data["is_pinned"] = bool(is_pinned)

            result = await self.sessions_collection.find_one_and_update(
                {"session_id": session_id},
                {"$set": update_data},
                return_document=True,
                projection={"_id": 0},
            )
            if result:
                return SessionMeta(**result)
            return None
        except Exception as exc:
            logger.error("Failed to update session %s: %s", session_id, exc, exc_info=True)
            return None

    async def soft_delete_session(self, session_id: str) -> bool:
        """Soft delete an existing session (mark is_deleted=True, deleted_at=now, retain messages)."""
        try:
            now = datetime.now(timezone.utc)
            res = await self.sessions_collection.update_one(
                {"session_id": session_id},
                {"$set": {"is_deleted": True, "deleted_at": now, "updated_at": now}},
            )
            return res.matched_count > 0
        except Exception as exc:
            logger.error("Failed to soft delete session %s: %s", session_id, exc, exc_info=True)
            return False

    async def restore_session(self, session_id: str) -> Optional[SessionMeta]:
        """Restore a soft-deleted session from Trash."""
        try:
            now = datetime.now(timezone.utc)
            result = await self.sessions_collection.find_one_and_update(
                {"session_id": session_id},
                {"$set": {"is_deleted": False, "deleted_at": None, "updated_at": now}},
                return_document=True,
                projection={"_id": 0},
            )
            if result:
                return SessionMeta(**result)
            return None
        except Exception as exc:
            logger.error("Failed to restore session %s: %s", session_id, exc, exc_info=True)
            return None

    async def permanent_delete_session(self, session_id: str) -> bool:
        """Permanently delete an existing session and all its messages from database."""
        try:
            res = await self.sessions_collection.delete_one({"session_id": session_id})
            if res.deleted_count == 0:
                return False
            await self.collection.delete_many({"session_id": session_id})
            logger.info("Permanently deleted session %s (deleted count: %d)", session_id, res.deleted_count)
            return True
        except Exception as exc:
            logger.error("Failed to permanently delete session %s: %s", session_id, exc, exc_info=True)
            return False

    async def clear_history(self, session_id: str) -> bool:
        """Alias for soft delete."""
        return await self.soft_delete_session(session_id=session_id)

    async def clear_all_sessions(self, student_id: Optional[str] = None) -> int:
        """Soft delete active sessions strictly scoped to student_id (or globally if None for Admin)."""
        try:
            now = datetime.now(timezone.utc)
            clean_sid = student_id.strip() if student_id and student_id.strip() else None
            filter_query: Dict[str, Any] = {"is_deleted": {"$ne": True}}
            if clean_sid:
                filter_query["student_id"] = clean_sid

            res = await self.sessions_collection.update_many(
                filter_query,
                {"$set": {"is_deleted": True, "deleted_at": now, "updated_at": now}},
            )
            logger.info("Cleared %d sessions to trash for student %s", res.modified_count, clean_sid)
            return res.modified_count
        except Exception as exc:
            logger.error("Failed to clear all sessions: %s", exc, exc_info=True)
            return 0

    async def empty_trash(self, student_id: Optional[str] = None) -> int:
        """Permanently delete all sessions currently in the Trash."""
        try:
            filter_query: Dict[str, Any] = {"is_deleted": True}
            if student_id and student_id.strip():
                filter_query["student_id"] = student_id.strip()

            trash_sessions = await self.sessions_collection.find(filter_query, {"session_id": 1}).to_list(length=500)
            if not trash_sessions:
                return 0

            session_ids = [s["session_id"] for s in trash_sessions if "session_id" in s]
            if session_ids:
                await self.collection.delete_many({"session_id": {"$in": session_ids}})
                res = await self.sessions_collection.delete_many({"session_id": {"$in": session_ids}})
                return res.deleted_count
            return 0
        except Exception as exc:
            logger.error("Failed to empty trash: %s", exc, exc_info=True)
            return 0

    async def cleanup_duplicate_generic_sessions(self, student_id: Optional[str] = None) -> int:
        """Clean up duplicate generic session titles and move orphan/test sessions to trash."""
        try:
            now_utc = datetime.now(timezone.utc)
            query_filter: Dict[str, Any] = {
                "$or": [
                    {"title": {"$regex": r"^\s*Trong tài liệu", "$options": "i"}},
                    {"title": {"$regex": r"^\s*Tài liệu trên", "$options": "i"}},
                ]
            }
            if student_id and student_id.strip():
                query_filter["student_id"] = student_id.strip()
            cursor = self.sessions_collection.find(query_filter)
            generic_sessions = await cursor.to_list(length=300)
            if not generic_sessions:
                return 0

            modified_count = 0
            for sess in generic_sessions:
                sid = sess.get("session_id", "")
                st_id = sess.get("student_id")
                is_deleted = sess.get("is_deleted", False)

                is_test = (
                    sid.startswith("test_")
                    or sid.startswith("img_")
                    or (st_id and (st_id.startswith("test_") or st_id.startswith("stu_")))
                )

                msgs = await self.collection.find({"session_id": sid}, {"_id": 0}).sort("timestamp", 1).to_list(length=50)
                if is_test or len(msgs) == 0:
                    if not is_deleted:
                        await self.sessions_collection.update_one(
                            {"session_id": sid},
                            {"$set": {"is_deleted": True, "deleted_at": now_utc, "updated_at": now_utc}}
                        )
                        modified_count += 1

            return modified_count
        except Exception as exc:
            logger.debug("Error cleaning up duplicate generic sessions: %s", exc)
            return 0

    # =========================================================================
    # STUDENT PROFILE & ADMIN ANALYTICS
    # =========================================================================

    async def get_student(self, student_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve student profile by student_id (never exposes pin_hash)."""
        if not student_id or not student_id.strip():
            return None
        try:
            return await self.students_collection.find_one(
                {"student_id": student_id.strip()},
                {"_id": 0, "pin_hash": 0},
            )
        except Exception as exc:
            logger.warning("Failed to get student %s: %s", student_id, exc)
            return None

    @staticmethod
    def _serialize_memory_profile(profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Convert nested memory_profile datetimes into ISO strings for safe API responses."""
        if not isinstance(profile, dict):
            return {}
        cleaned = dict(profile)
        if isinstance(cleaned.get("updated_at"), datetime):
            cleaned["updated_at"] = cleaned["updated_at"].isoformat()
        return cleaned

    async def get_student_memory(self, student_id: str) -> Dict[str, Any]:
        """Read nested long-term memory_profile for an authenticated student."""
        clean_sid = (student_id or "").strip()
        if not clean_sid:
            return {}
        try:
            doc = await self.students_collection.find_one(
                {"student_id": clean_sid},
                {"_id": 0, "memory_profile": 1},
            )
            raw_profile = doc.get("memory_profile") if isinstance(doc, dict) else None
            return self._serialize_memory_profile(raw_profile)
        except Exception as exc:
            logger.warning("Failed to read memory_profile for %s: %s", clean_sid, exc)
            return {}

    async def update_student_memory(
        self,
        student_id: str,
        updates: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Merge extracted academic facts into students.memory_profile without overwriting existing fields."""
        clean_sid = (student_id or "").strip()
        if not clean_sid or not isinstance(updates, dict) or not updates:
            return await self.get_student_memory(clean_sid) if clean_sid else {}

        try:
            existing_doc = await self.students_collection.find_one(
                {"student_id": clean_sid},
                {"_id": 0, "memory_profile": 1},
            )
            existing_mem = (
                existing_doc.get("memory_profile")
                if isinstance(existing_doc, dict) and isinstance(existing_doc.get("memory_profile"), dict)
                else {}
            )
            from app.services.agent.memory import merge_memory_profile

            merged_mem = merge_memory_profile(existing_mem, updates)
            now = datetime.now(timezone.utc)
            await self.students_collection.update_one(
                {"student_id": clean_sid},
                {
                    "$set": {
                        "memory_profile": merged_mem,
                        "last_active": now,
                    },
                    "$setOnInsert": {
                        "student_id": clean_sid,
                        "full_name": f"Sinh viên {clean_sid}",
                        "faculty": "Công nghệ Thông tin",
                        "role": "student",
                        "created_at": now,
                    },
                },
                upsert=True,
            )
            return self._serialize_memory_profile(merged_mem)
        except Exception as exc:
            logger.warning("Failed to update memory_profile for %s: %s", clean_sid, exc)
            return {}

    async def clear_student_memory(self, student_id: str) -> bool:
        """Clear long-term memory_profile for a single student."""
        clean_sid = (student_id or "").strip()
        if not clean_sid:
            return False
        try:
            res = await self.students_collection.update_one(
                {"student_id": clean_sid},
                {"$unset": {"memory_profile": ""}},
            )
            return bool(res.matched_count > 0)
        except Exception as exc:
            logger.warning("Failed to clear memory_profile for %s: %s", clean_sid, exc)
            return False

    async def authenticate_or_provision_student(
        self,
        student_id: str,
        pin: str,
        full_name: Optional[str] = None,
        faculty: Optional[str] = None,
    ) -> Optional[StudentModel]:
        """Verify student PIN (auto-provisioning demo account with STUDENT_DEFAULT_PIN)."""
        clean_id = (student_id or "").strip()
        clean_pin = (pin or "").strip()
        if not clean_id or not clean_pin:
            return None

        now = datetime.now(timezone.utc)
        existing = await self.students_collection.find_one({"student_id": clean_id})

        if existing and existing.get("pin_hash"):
            pin_valid = await asyncio.to_thread(verify_student_pin, clean_pin, str(existing["pin_hash"]))
            if not pin_valid:
                return None
            update_fields: Dict[str, Any] = {"last_active": now, "role": "student"}
            if full_name and full_name.strip():
                update_fields["full_name"] = full_name.strip()
            if faculty and faculty.strip():
                update_fields["faculty"] = faculty.strip()
            updated = await self.students_collection.find_one_and_update(
                {"student_id": clean_id},
                {"$set": update_fields},
                return_document=True,
                projection={"_id": 0, "pin_hash": 0},
            )
            return StudentModel(**updated)

        default_pin = (getattr(settings, "STUDENT_DEFAULT_PIN", "123456") or "123456").strip()
        if not hmac.compare_digest(clean_pin, default_pin):
            return None

        pin_hash = await asyncio.to_thread(hash_student_pin, clean_pin)
        if not existing:
            doc = {
                "student_id": clean_id,
                "full_name": (full_name or f"Sinh viên {clean_id}").strip(),
                "faculty": (faculty or "Công nghệ Thông tin").strip(),
                "role": "student",
                "pin_hash": pin_hash,
                "created_at": now,
                "last_active": now,
            }
            await self.students_collection.insert_one(doc)
            doc.pop("_id", None)
            doc.pop("pin_hash", None)
            return StudentModel(**doc)

        update_legacy: Dict[str, Any] = {
            "pin_hash": pin_hash,
            "last_active": now,
            "role": "student",
        }
        if full_name and full_name.strip():
            update_legacy["full_name"] = full_name.strip()
        if faculty and faculty.strip():
            update_legacy["faculty"] = faculty.strip()
        updated = await self.students_collection.find_one_and_update(
            {"student_id": clean_id},
            {"$set": update_legacy},
            return_document=True,
            projection={"_id": 0, "pin_hash": 0},
        )
        return StudentModel(**updated)

    async def upsert_student(
        self,
        student_id: str,
        full_name: Optional[str] = None,
        faculty: Optional[str] = None,
        role: Optional[str] = None,
    ) -> StudentModel:
        """Register or update a student profile in the students collection."""
        try:
            clean_id = student_id.strip()
            now = datetime.now(timezone.utc)
            existing = await self.students_collection.find_one({"student_id": clean_id})

            # Always enforce 'student' role on student-login regardless of client input
            assigned_role = "student"

            if not existing:
                doc = {
                    "student_id": clean_id,
                    "full_name": (full_name or f"Sinh viên {clean_id}").strip(),
                    "faculty": (faculty or "Công nghệ Thông tin").strip(),
                    "role": assigned_role,
                    "created_at": now,
                    "last_active": now,
                }
                await self.students_collection.insert_one(doc)
                doc.pop("_id", None)
                return StudentModel(**doc)
            else:
                update_fields: Dict[str, Any] = {"last_active": now, "role": assigned_role}
                if full_name and full_name.strip():
                    update_fields["full_name"] = full_name.strip()
                if faculty and faculty.strip():
                    update_fields["faculty"] = faculty.strip()

                updated = await self.students_collection.find_one_and_update(
                    {"student_id": clean_id},
                    {"$set": update_fields},
                    return_document=True,
                    projection={"_id": 0},
                )
                return StudentModel(**updated)
        except Exception as exc:
            logger.error("Failed to upsert student %s: %s", student_id, exc, exc_info=True)
            raise exc

    async def get_admin_stats(self) -> AdminStatsResponse:
        """Compute aggregated administration metrics for the Admin Dashboard."""
        try:
            db = get_database()
            official_filter: Dict[str, Any] = {
                "chunk_id": {"$ne": "__init_system_marker__"},
                "metadata.filename": {"$ne": "init_system.txt"},
                "metadata.scope": {"$ne": "student"},
                "metadata.student_id": {"$in": [None, ""]},
            }

            distinct_docs, total_chunks, total_students, total_sessions = await asyncio.gather(
                db[settings.VECTOR_COLLECTION].distinct("metadata.doc_id", official_filter),
                db[settings.VECTOR_COLLECTION].count_documents(official_filter),
                self.students_collection.count_documents({}),
                self.sessions_collection.count_documents({"is_deleted": {"$ne": True}}),
            )

            valid_docs = [d for d in distinct_docs if d and d not in ("__init__", "__init_system_marker__")]
            total_documents = len(valid_docs)

            return AdminStatsResponse(
                total_documents=total_documents,
                total_chunks=total_chunks,
                total_students=total_students,
                total_sessions=total_sessions,
                total_vector_chunks=total_chunks,
                total_chat_sessions=total_sessions,
                timestamp=datetime.now(timezone.utc),
            )
        except Exception as exc:
            logger.error("Failed to compute admin stats from MongoDB: %s", exc, exc_info=True)
            raise exc

    async def get_admin_overview_details(self, limit: int = 50) -> Dict[str, Any]:
        """Fetch registered students and recent sessions for the Admin inspection modal."""
        try:
            students_cursor = (
                self.students_collection.find({}, {"_id": 0, "pin_hash": 0})
                .sort("last_active", -1)
                .limit(limit)
            )
            sessions_cursor = (
                self.sessions_collection.find({"is_deleted": {"$ne": True}}, {"_id": 0})
                .sort("updated_at", -1)
                .limit(limit)
            )
            students, sessions = await asyncio.gather(
                students_cursor.to_list(length=limit),
                sessions_cursor.to_list(length=limit),
            )
            for st in students:
                for k in ("created_at", "last_active"):
                    if isinstance(st.get(k), datetime):
                        st[k] = st[k].isoformat()
            for ss in sessions:
                for k in ("created_at", "updated_at", "deleted_at"):
                    if isinstance(ss.get(k), datetime):
                        ss[k] = ss[k].isoformat()

            return {
                "total_students": len(students),
                "total_sessions": len(sessions),
                "students": students,
                "sessions": sessions,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.error("Failed to fetch admin overview details: %s", exc, exc_info=True)
            raise exc

    # =========================================================================
    # GPA & SCHOLARSHIP CONFIGURATION (system_configs)
    # =========================================================================

    async def get_gpa_config(self) -> GpaConfigModel:
        """Fetch active GPA calculation and scholarship config, seeding defaults if missing."""
        try:
            doc = await self.system_configs_collection.find_one(
                {"config_id": "ntu_gpa_config"},
                {"_id": 0},
            )
            if not doc:
                default_cfg = get_default_gpa_config()
                await self.system_configs_collection.replace_one(
                    {"config_id": "ntu_gpa_config"},
                    default_cfg.model_dump(),
                    upsert=True,
                )
                return default_cfg
            return GpaConfigModel(**doc)
        except Exception as exc:
            logger.error("Failed to retrieve GPA config from MongoDB: %s", exc, exc_info=True)
            raise exc

    async def update_gpa_config(self, config: GpaConfigModel) -> GpaConfigModel:
        """Persist updated GPA calculation and scholarship rules to MongoDB."""
        try:
            config.config_id = "ntu_gpa_config"
            config.updated_at = datetime.now(timezone.utc)
            await self.system_configs_collection.replace_one(
                {"config_id": "ntu_gpa_config"},
                config.model_dump(),
                upsert=True,
            )
            return config
        except Exception as exc:
            logger.error("Failed to update GPA config in MongoDB: %s", exc, exc_info=True)
            raise exc

    async def reset_gpa_config(self) -> GpaConfigModel:
        """Reset GPA calculation and scholarship rules to NTU defaults."""
        try:
            default_cfg = get_default_gpa_config()
            await self.system_configs_collection.replace_one(
                {"config_id": "ntu_gpa_config"},
                default_cfg.model_dump(),
                upsert=True,
            )
            return default_cfg
        except Exception as exc:
            logger.error("Failed to reset GPA config in MongoDB: %s", exc, exc_info=True)
            raise exc

    # =========================================================================
    # HUMAN-IN-THE-LOOP (HITL) APPROVAL REQUESTS (stored in system_configs)
    # =========================================================================

    @staticmethod
    def _serialize_hitl_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
        """Strip MongoDB/internal keys and serialize datetime fields for JSON output."""
        cleaned = dict(doc)
        cleaned.pop("_id", None)
        cleaned.pop("config_id", None)
        cleaned.pop("kind", None)
        for key in ("created_at", "reviewed_at", "resolved_at", "notified_at"):
            if isinstance(cleaned.get(key), datetime):
                cleaned[key] = cleaned[key].isoformat()
        cleaned.setdefault("student_notified", False)
        cleaned["student_notified"] = bool(cleaned["student_notified"])
        if "admin_note" not in cleaned:
            cleaned["admin_note"] = str(cleaned.get("review_note") or "")
        return cleaned

    async def create_hitl_request(
        self,
        student_id: str,
        action_type: str,
        summary: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persist a new pending HITL approval request in the system_configs collection."""
        clean_sid = (student_id or "").strip()
        clean_action = (action_type or "").strip().lower()
        clean_summary = (summary or "").strip()
        if not clean_sid or not clean_action or not clean_summary:
            raise ValueError("student_id, action_type, and summary are required for HITL request.")

        now = datetime.now(timezone.utc)
        request_id = f"HITL-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
        doc = {
            "config_id": f"hitl_{request_id}",
            "kind": "hitl_approval_request",
            "request_id": request_id,
            "student_id": clean_sid,
            "action_type": clean_action,
            "summary": clean_summary,
            "payload": dict(payload or {}),
            "status": "pending_approval",
            "created_at": now,
            "reviewed_by": None,
            "reviewed_at": None,
            "review_note": "",
            "resolved_at": None,
            "admin_note": "",
            "student_notified": False,
        }
        await self.system_configs_collection.insert_one(doc)
        return self._serialize_hitl_doc(doc)

    async def get_hitl_request(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve a single HITL approval request by request_id."""
        clean_id = (request_id or "").strip()
        if not clean_id:
            return None
        doc = await self.system_configs_collection.find_one(
            {"kind": "hitl_approval_request", "request_id": clean_id},
            {"_id": 0, "config_id": 0, "kind": 0},
        )
        return self._serialize_hitl_doc(doc) if doc else None

    async def list_hitl_requests(
        self,
        status_filter: Optional[str] = None,
        student_id: Optional[str] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """List HITL approval requests with summary status counters."""
        base_filter: Dict[str, Any] = {"kind": "hitl_approval_request"}
        if student_id and student_id.strip():
            base_filter["student_id"] = student_id.strip()

        query_filter = dict(base_filter)
        if status_filter and status_filter in {"pending_approval", "approved", "rejected"}:
            query_filter["status"] = status_filter

        cursor = (
            self.system_configs_collection.find(query_filter, {"_id": 0, "config_id": 0, "kind": 0})
            .sort("created_at", -1)
            .limit(max(1, min(limit, 200)))
        )

        docs, pending_count, approved_count, rejected_count = await asyncio.gather(
            cursor.to_list(length=max(1, min(limit, 200))),
            self.system_configs_collection.count_documents({**base_filter, "status": "pending_approval"}),
            self.system_configs_collection.count_documents({**base_filter, "status": "approved"}),
            self.system_configs_collection.count_documents({**base_filter, "status": "rejected"}),
        )

        items = [self._serialize_hitl_doc(doc) for doc in docs]
        return {
            "total": pending_count + approved_count + rejected_count,
            "pending_count": pending_count,
            "approved_count": approved_count,
            "rejected_count": rejected_count,
            "items": items,
        }

    async def decide_hitl_request(
        self,
        request_id: str,
        decision: str,
        reviewed_by: str = "ntu_admin",
        review_note: str = "",
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """Atomically approve or reject a pending_approval HITL request."""
        clean_id = (request_id or "").strip()
        if not clean_id or decision not in {"approved", "rejected"}:
            return "not_found", None

        now = datetime.now(timezone.utc)
        clean_note = (review_note or "").strip()
        updated = await self.system_configs_collection.find_one_and_update(
            {
                "kind": "hitl_approval_request",
                "request_id": clean_id,
                "status": "pending_approval",
            },
            {
                "$set": {
                    "status": decision,
                    "reviewed_by": (reviewed_by or "ntu_admin").strip(),
                    "reviewed_at": now,
                    "review_note": clean_note,
                    "resolved_at": now,
                    "admin_note": clean_note,
                    "student_notified": False,
                }
            },
            return_document=True,
            projection={"_id": 0, "config_id": 0, "kind": 0},
        )
        if updated:
            return "ok", self._serialize_hitl_doc(updated)

        existing = await self.get_hitl_request(clean_id)
        if existing is None:
            return "not_found", None
        return "already_decided", existing

    async def list_unnotified_resolved_hitl(
        self,
        student_id: str,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """List approved/rejected HITL requests not yet acknowledged by the owning student."""
        clean_sid = (student_id or "").strip()
        if not clean_sid:
            return []
        try:
            capped = max(1, min(limit, 50))
            cursor = (
                self.system_configs_collection.find(
                    {
                        "kind": "hitl_approval_request",
                        "student_id": clean_sid,
                        "status": {"$in": ["approved", "rejected"]},
                        "student_notified": {"$ne": True},
                    },
                    {"_id": 0, "config_id": 0, "kind": 0},
                )
                .sort([("resolved_at", -1), ("reviewed_at", -1), ("created_at", -1)])
                .limit(capped)
            )
            docs = await cursor.to_list(length=capped)
            return [self._serialize_hitl_doc(doc) for doc in docs]
        except Exception as exc:
            logger.warning("Failed to list unnotified HITL requests for %s: %s", clean_sid, exc)
            return []

    async def ack_student_hitl_notifications(
        self,
        student_id: str,
        request_ids: Optional[List[str]] = None,
    ) -> int:
        """Mark resolved HITL requests as student_notified=True strictly for the owning student."""
        clean_sid = (student_id or "").strip()
        if not clean_sid:
            return 0
        try:
            query_filter: Dict[str, Any] = {
                "kind": "hitl_approval_request",
                "student_id": clean_sid,
                "status": {"$in": ["approved", "rejected"]},
                "student_notified": {"$ne": True},
            }
            if request_ids:
                clean_ids = [rid.strip() for rid in request_ids if isinstance(rid, str) and rid.strip()]
                if not clean_ids:
                    return 0
                query_filter["request_id"] = {"$in": clean_ids}

            now = datetime.now(timezone.utc)
            res = await self.system_configs_collection.update_many(
                query_filter,
                {"$set": {"student_notified": True, "notified_at": now}},
            )
            return int(res.modified_count)
        except Exception as exc:
            logger.warning("Failed to acknowledge HITL notifications for %s: %s", clean_sid, exc)
            return 0

    async def get_proactive_config(self) -> Dict[str, Any]:
        """Load proactive DATN deadline and GPA thresholds fail-open from system_configs."""
        defaults: Dict[str, Any] = {
            "datn_deadline": "2026-06-15",
            "datn_warn_days": 30,
            "gpa_warning_threshold": 2.0,
            "gpa_datn_min": 2.0,
        }
        try:
            gpa_cfg = await self.get_gpa_config()
            defaults.update(
                {
                    "datn_deadline": gpa_cfg.datn_deadline,
                    "datn_warn_days": int(gpa_cfg.datn_warn_days),
                    "gpa_warning_threshold": float(gpa_cfg.gpa_warning_threshold),
                    "gpa_datn_min": float(gpa_cfg.gpa_datn_min),
                }
            )
        except Exception as exc:
            logger.debug("Using fallback proactive config defaults: %s", exc)

        try:
            override_doc = await self.system_configs_collection.find_one(
                {"config_id": "ntu_proactive_config"},
                {"_id": 0},
            )
            if isinstance(override_doc, dict):
                for key in ("datn_deadline", "datn_warn_days", "gpa_warning_threshold", "gpa_datn_min"):
                    if key in override_doc:
                        defaults[key] = override_doc[key]
        except Exception as exc:
            logger.debug("Optional proactive config override lookup skipped: %s", exc)

        return defaults

    async def export_student_data(self, student_id: Optional[str] = None) -> Dict[str, Any]:
        """Export session and message history as JSON for backup."""
        try:
            clean_sid = student_id.strip() if student_id and student_id.strip() else None
            sess_filter: Dict[str, Any] = {"is_deleted": {"$ne": True}}
            if clean_sid:
                sess_filter["student_id"] = clean_sid

            sessions = await self.sessions_collection.find(sess_filter, {"_id": 0}).to_list(length=1000)
            session_ids = [s["session_id"] for s in sessions if "session_id" in s]

            msg_filter: Dict[str, Any] = {"session_id": {"$in": session_ids}}
            messages = await self.collection.find(msg_filter, {"_id": 0}).sort("timestamp", 1).to_list(length=5000)

            for s in sessions:
                for k in ("created_at", "updated_at", "deleted_at"):
                    if isinstance(s.get(k), datetime):
                        s[k] = s[k].isoformat()
            for m in messages:
                if isinstance(m.get("timestamp"), datetime):
                    m["timestamp"] = m["timestamp"].isoformat()

            return {
                "version": "1.0",
                "student_id": clean_sid,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "total_sessions": len(sessions),
                "total_messages": len(messages),
                "sessions": sessions,
                "messages": messages,
            }
        except Exception as exc:
            logger.error("Failed to export student data: %s", exc, exc_info=True)
            raise exc

    async def import_student_data(
        self,
        backup_data: Dict[str, Any],
        student_id: Optional[str] = None,
        is_admin: bool = False,
    ) -> Dict[str, Any]:
        """Restore student chat sessions and histories from JSON backup payload without session takeover."""
        try:
            raw_sessions = backup_data.get("sessions", [])
            raw_messages = backup_data.get("messages", [])
            sessions_data = raw_sessions if isinstance(raw_sessions, list) else []
            messages_data = raw_messages if isinstance(raw_messages, list) else []
            raw_backup_sid = backup_data.get("student_id")
            clean_sid = (
                student_id.strip()
                if isinstance(student_id, str) and student_id.strip()
                else (raw_backup_sid.strip() if isinstance(raw_backup_sid, str) and raw_backup_sid.strip() else None)
            )

            restored_sessions = 0
            restored_messages = 0
            remapped_sessions = 0
            skipped_messages = 0
            session_id_map: Dict[str, str] = {}
            checked_msg_owners: Dict[str, Optional[Dict[str, Any]]] = {}

            for s in sessions_data:
                if not isinstance(s, dict):
                    continue
                raw_sid = s.get("session_id")
                sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
                if not sid:
                    continue

                if sid in session_id_map:
                    target_sid = session_id_map[sid]
                else:
                    existing = await self.sessions_collection.find_one(
                        {"session_id": sid},
                        {"student_id": 1},
                    )
                    if existing and existing.get("student_id") != clean_sid and not is_admin:
                        target_sid = f"imp_{uuid.uuid4().hex[:12]}"
                        remapped_sessions += 1
                        logger.warning(
                            "Remapped colliding foreign session_id during import (%s -> %s)",
                            sid,
                            target_sid,
                            extra={
                                "stage": "authz",
                                "event": "authz_import_session_remapped",
                                "status": "ok",
                                "meta": {
                                    "original_session_id": sid,
                                    "remapped_session_id": target_sid,
                                    "importer_student_id": clean_sid,
                                },
                            },
                        )
                    else:
                        target_sid = sid
                    session_id_map[sid] = target_sid

                s_copy = dict(s)
                s_copy.pop("_id", None)
                s_copy["session_id"] = target_sid
                if clean_sid:
                    s_copy["student_id"] = clean_sid
                for k in ("created_at", "updated_at", "deleted_at"):
                    if isinstance(s_copy.get(k), str):
                        try:
                            s_copy[k] = datetime.fromisoformat(s_copy[k])
                        except Exception:
                            pass
                await self.sessions_collection.update_one({"session_id": target_sid}, {"$set": s_copy}, upsert=True)
                restored_sessions += 1

            for m in messages_data:
                if not isinstance(m, dict):
                    continue
                raw_mid_sid = m.get("session_id")
                mid_sid = raw_mid_sid.strip() if isinstance(raw_mid_sid, str) and raw_mid_sid.strip() else None
                if not mid_sid:
                    continue

                if mid_sid in session_id_map:
                    target_mid_sid = session_id_map[mid_sid]
                elif not is_admin:
                    if mid_sid not in checked_msg_owners:
                        checked_msg_owners[mid_sid] = await self.sessions_collection.find_one(
                            {"session_id": mid_sid},
                            {"student_id": 1},
                        )
                    existing_msg_sess = checked_msg_owners[mid_sid]
                    if existing_msg_sess and existing_msg_sess.get("student_id") != clean_sid:
                        skipped_messages += 1
                        logger.warning(
                            "Skipped importing message into foreign session %s",
                            mid_sid,
                            extra={
                                "stage": "authz",
                                "event": "authz_import_message_skipped",
                                "status": "error",
                                "meta": {
                                    "session_id": mid_sid,
                                    "importer_student_id": clean_sid,
                                },
                            },
                        )
                        continue
                    target_mid_sid = mid_sid
                else:
                    target_mid_sid = mid_sid

                m_copy = dict(m)
                m_copy.pop("_id", None)
                m_copy["session_id"] = target_mid_sid
                if clean_sid:
                    m_copy["student_id"] = clean_sid
                if isinstance(m_copy.get("timestamp"), str):
                    try:
                        m_copy["timestamp"] = datetime.fromisoformat(m_copy["timestamp"])
                    except Exception:
                        pass
                await self.collection.update_one(
                    {"session_id": target_mid_sid, "timestamp": m_copy.get("timestamp"), "content": m_copy.get("content")},
                    {"$set": m_copy},
                    upsert=True,
                )
                restored_messages += 1

            return {
                "status": "success",
                "message": f"Khôi phục thành công {restored_sessions} phiên và {restored_messages} tin nhắn.",
                "restored_sessions": restored_sessions,
                "restored_messages": restored_messages,
                "remapped_sessions": remapped_sessions,
                "skipped_messages": skipped_messages,
            }
        except Exception as exc:
            logger.error("Failed to import student data: %s", exc, exc_info=True)
            raise exc


# Singleton chat repository instance
chat_repo: ChatRepository = ChatRepository()
