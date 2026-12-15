"""Repository handling Academic Office configuration, analytics, and HITL approvals in MongoDB."""
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from motor.motor_asyncio import AsyncIOMotorCollection

from app.core.config import settings
from app.db.mongodb import get_database
from app.models.chat_model import (
    AdminStatsResponse,
    GpaConfigModel,
    GradeScaleItem,
    ScholarshipRules,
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
        datn_deadline="2026-12-28",
        datn_warn_days=30,
        gpa_warning_threshold=2.00,
        gpa_datn_min=2.00,
        updated_at=datetime.now(timezone.utc),
    )


class AdminRepository:
    """Repository handling system_configs (GPA, proactive thresholds, HITL approvals) and admin metrics."""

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
    # ADMIN ANALYTICS
    # =========================================================================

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

    async def get_proactive_config(self) -> Dict[str, Any]:
        """Load proactive DATN deadline and GPA thresholds fail-open from system_configs."""
        defaults: Dict[str, Any] = {
            "datn_deadline": "2026-12-28",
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


admin_repo: AdminRepository = AdminRepository()
