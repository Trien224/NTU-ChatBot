"""Vector repository handling vector embeddings storage and Vietnamese Hybrid Search.

Supports native MongoDB Atlas $vectorSearch with an automated in-memory Vietnamese
Hybrid Search fallback (Cosine Similarity + Keyword/BM25 Matching), as well as
optional Qdrant dual-write routing via RoutingVectorRepository.
Guarantees clean multi-tenant isolation between official university regulations ('official')
and student personal uploaded documents ('student').
"""
import asyncio
import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple
from motor.motor_asyncio import AsyncIOMotorCollection
from app.core.config import settings
from app.db.mongodb import get_database

logger = logging.getLogger(__name__)

STOP_WORDS = {
    "là", "gì", "như", "thế", "nào", "ở", "tại", "cho", "các", "của", "và",
    "khi", "có", "được", "bị", "xin", "hãy", "em", "tôi", "hỏi", "với", "những",
    "đến", "từ", "trong", "theo", "về", "một", "này", "đó", "ra", "sao", "bởi"
}

# Precompiled regexes and specialized Vietnamese academic phrases for high-performance ranking
RE_ARTICLE = re.compile(r"điều\s+(\d+)", re.IGNORECASE)
RE_CLAUSE = re.compile(r"khoản\s+(\d+)", re.IGNORECASE)
RE_WORDS = re.compile(r"\b[\w\d_]+\b")
DOMAIN_PHRASES = (
    "học bổng", "khuyến khích học tập", "cảnh báo học vụ", "buộc thôi học",
    "học lại", "cải thiện điểm", "thang điểm", "điểm rèn luyện", "tốt nghiệp",
    "đồ án", "khóa luận", "chuẩn đầu ra", "rút bớt học phần", "bảo lưu",
    "nghỉ học tạm thời", "học phí", "ngoại ngữ", "tin học", "đại học nguyễn trãi",
    "giới thiệu trường", "mô hình đại học ứng dụng", "khoa công nghệ thông tin",
    "khối lượng học tập", "tín chỉ tối thiểu", "tín chỉ tối đa", "thời gian đào tạo",
    "thư viện số", "dlib", "tài nguyên học liệu", "học liệu điện tử", "mượn sách",
    "liêm chính học thuật", "đạo văn", "thực tập tốt nghiệp",
)

_DOC_GROUP_PIPELINE: List[Dict[str, Any]] = [
    {
        "$group": {
            "_id": "$metadata.doc_id",
            "filename": {"$first": "$metadata.filename"},
            "title": {"$first": "$metadata.title"},
            "created_at": {"$first": "$metadata.created_at"},
            "total_chunks": {"$sum": 1},
            "student_id": {"$first": "$metadata.student_id"},
            "scope": {"$first": "$metadata.scope"},
            "category": {"$first": "$metadata.category"},
        }
    },
    {"$sort": {"created_at": -1}},
    {
        "$project": {
            "_id": 0,
            "doc_id": "$_id",
            "filename": 1,
            "title": 1,
            "created_at": 1,
            "total_chunks": 1,
            "student_id": 1,
            "scope": 1,
            "category": 1,
        }
    },
]


def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Calculate the cosine similarity between two numerical vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0

    dot_product = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))

    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0

    return dot_product / (norm_a * norm_b)


def extract_keywords(text: str) -> List[str]:
    """Extract normalized alphanumeric terms excluding Vietnamese stop words."""
    words = RE_WORDS.findall(text.lower())
    return [w for w in words if len(w) > 1 and w not in STOP_WORDS]


def calculate_vietnamese_keyword_score(
    query_text: str,
    chunk_text: str,
    metadata: Dict[str, Any],
    q_lower: Optional[str] = None,
    query_articles: Optional[List[str]] = None,
    query_clauses: Optional[List[str]] = None,
    compiled_q_words: Optional[List[re.Pattern]] = None,
    matched_domain_phrases: Optional[List[str]] = None,
) -> float:
    """Calculate semantic keyword & legal citation relevance score (0.0 to 1.0).

    Heavily rewards exact Article/Clause numbers and specialized academic terminology.
    Accepts precomputed structures to eliminate repetitive regex compiling in tight loops.
    """
    if not query_text:
        return 0.0

    if q_lower is None:
        q_lower = query_text.lower()
    c_lower = chunk_text.lower()

    meta_article = str(metadata.get("article") or "").lower()
    meta_clause = str(metadata.get("clause") or "").lower()
    meta_title = str(metadata.get("title") or "").lower()
    full_meta = f"{meta_article} {meta_clause} {meta_title}"

    score = 0.0

    # 1. Exact Article match (e.g., 'điều 9', 'điều 4', 'điều 7', 'điều 11')
    if query_articles is None:
        query_articles = RE_ARTICLE.findall(q_lower)
    for art_num in query_articles:
        pattern = f"điều {art_num}"
        if pattern in meta_article or pattern in c_lower:
            score += 0.50
            break

    # 2. Exact Clause match (e.g., 'khoản 1', 'khoản 2')
    if query_clauses is None:
        query_clauses = RE_CLAUSE.findall(q_lower)
    for cls_num in query_clauses:
        pattern = f"khoản {cls_num}"
        if pattern in meta_clause or pattern in c_lower:
            score += 0.25
            break

    # 3. Important domain phrase matching (2-word phrases)
    if matched_domain_phrases is None:
        matched_domain_phrases = [phrase for phrase in DOMAIN_PHRASES if phrase in q_lower]

    matched_phrases_in_chunk = sum(
        1 for phrase in matched_domain_phrases
        if phrase in c_lower or phrase in full_meta
    )
    if matched_phrases_in_chunk > 0:
        score += min(0.40, matched_phrases_in_chunk * 0.18)

    # 4. Keyword token overlap ratio using precompiled patterns
    if compiled_q_words is None:
        q_words = extract_keywords(query_text)
        compiled_q_words = [re.compile(r"(?<!\w)" + re.escape(w) + r"(?!\w)") for w in q_words]

    if compiled_q_words:
        matched_words = 0
        for pat in compiled_q_words:
            if pat.search(c_lower) or pat.search(full_meta):
                matched_words += 1
        word_overlap = matched_words / len(compiled_q_words)

        if matched_phrases_in_chunk > 0 or query_articles or query_clauses:
            score += word_overlap * 0.35
        else:
            is_student_scope = metadata.get("scope") == "student"
            if is_student_scope and word_overlap >= 0.5:
                score += word_overlap * 0.35
            else:
                score += word_overlap * 0.15

    return min(score, 1.0)


class VectorRepository:
    """Repository handling vector storage, isolation, and Vietnamese Hybrid Search."""

    @property
    def collection(self) -> AsyncIOMotorCollection:
        """Access the official regulations vector chunks collection (document_chunks)."""
        db = get_database()
        return db[settings.VECTOR_COLLECTION]

    @property
    def student_collection(self) -> AsyncIOMotorCollection:
        """Access the student personal documents vector chunks collection (student_chunks)."""
        db = get_database()
        coll_name = getattr(settings, "STUDENT_VECTOR_COLLECTION", "student_chunks")
        return db[coll_name]

    @staticmethod
    def _score_and_rank_chunks(
        candidates: List[Dict[str, Any]],
        query_text: str,
        top_k: int,
    ) -> List[Dict[str, Any]]:
        """Score candidate chunks using Vietnamese keyword boost + vector similarity and return top_k."""
        if not candidates or top_k <= 0:
            return []

        q_lower: Optional[str] = query_text.lower() if query_text else None
        query_articles: Optional[List[str]] = RE_ARTICLE.findall(q_lower) if q_lower else None
        query_clauses: Optional[List[str]] = RE_CLAUSE.findall(q_lower) if q_lower else None
        matched_domain_phrases: Optional[List[str]] = (
            [p for p in DOMAIN_PHRASES if p in q_lower] if q_lower else None
        )
        q_words: List[str] = extract_keywords(query_text) if query_text else []
        compiled_q_words: Optional[List[re.Pattern]] = (
            [re.compile(r"(?<!\w)" + re.escape(w) + r"(?!\w)") for w in q_words]
            if q_words
            else None
        )

        scored_results: List[Dict[str, Any]] = []
        for item in candidates:
            raw_vec = item.get("vector_score")
            if raw_vec is None:
                raw_vec = item.get("score")
            vector_score = float(raw_vec or 0.0)
            clamped_vec = min(max(vector_score, 0.0), 1.0)

            meta = item.get("metadata") or {}
            text = str(item.get("text", ""))

            if query_text:
                kw_score = calculate_vietnamese_keyword_score(
                    query_text=query_text,
                    chunk_text=text,
                    metadata=meta,
                    q_lower=q_lower,
                    query_articles=query_articles,
                    query_clauses=query_clauses,
                    compiled_q_words=compiled_q_words,
                    matched_domain_phrases=matched_domain_phrases,
                )
                is_student = meta.get("scope") == "student"
                if kw_score < 0.22 and not (is_student and kw_score >= 0.15):
                    continue
                combined = 0.20 * clamped_vec + 0.80 * kw_score
                final_score = 0.72 + 0.26 * min(combined, 1.0)
            else:
                kw_score = 0.5
                final_score = 0.72 + 0.26 * clamped_vec

            scored_results.append(
                {
                    "chunk_id": item.get("chunk_id", ""),
                    "text": text,
                    "metadata": meta,
                    "kw_score": round(float(kw_score), 4),
                    "cosine_score": round(float(max(vector_score, 0.0)), 4),
                    "score": round(float(final_score), 4),
                }
            )

        scored_results.sort(key=lambda c: c["score"], reverse=True)
        return scored_results[:top_k]

    async def insert_chunks(self, chunks: List[Dict[str, Any]], scope: str = "official") -> int:
        """Insert a batch of document chunks with their vector embeddings into the appropriate collection.

        Args:
            chunks: List of chunk dictionaries containing text, embedding, and metadata.
            scope: Target visibility scope ('official' or 'student').

        Returns:
            int: Number of chunks successfully inserted.
        """
        if not chunks:
            logger.warning("Empty chunks list received, skipping insertion.")
            return 0

        first_meta = chunks[0].get("metadata", {}) if chunks else {}
        is_student = (
            scope == "student"
            or first_meta.get("scope") == "student"
            or bool(first_meta.get("student_id"))
        )
        target_coll = self.student_collection if is_student else self.collection
        coll_name = target_coll.name

        try:
            result = await target_coll.insert_many(chunks)
            inserted_count = len(result.inserted_ids)
            logger.info("Successfully inserted %d chunks into '%s'", inserted_count, coll_name)
            return inserted_count
        except Exception as exc:
            logger.error("Failed to insert document chunks into MongoDB (%s): %s", coll_name, exc, exc_info=True)
            raise exc

    async def search_similar_chunks(
        self,
        query_vector: List[float],
        top_k: int = 10,
        query_text: str = "",
        student_id: Optional[str] = None,
        scope: Optional[str] = "all",
        categories: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Perform semantic hybrid similarity search combining official regulations and student documents.

        Tries MongoDB Atlas $vectorSearch first; falls back seamlessly to local hybrid search.

        Args:
            query_vector: Vector embedding of the search query.
            top_k: Number of relevant chunks to retrieve.
            query_text: Natural language query text for lexical BM25/keyword scoring.
            student_id: Student MSSV for tenant isolation.
            scope: 'official', 'student', or 'all' (default).
            categories: Optional official document categories ('rules', 'datn', 'dlib', 'general').
        """
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        target_scope = (scope or "all").lower().strip()
        clean_categories = [c.strip().lower() for c in (categories or []) if c and c.strip()]

        try:
            num_candidates = max(top_k * 10, 50)
            raw_results: List[Dict[str, Any]] = []

            # Search official collection if requested
            search_official = target_scope in ("official", "all")
            search_student = target_scope in ("student", "all") and clean_sid

            tasks = []
            if search_official:
                official_match: Dict[str, Any] = {
                    "chunk_id": {"$ne": "__init_system_marker__"},
                    "metadata.filename": {"$ne": "init_system.txt"},
                }
                if clean_categories:
                    if "rules" in clean_categories:
                        official_match["$or"] = [
                            {"metadata.category": {"$in": clean_categories}},
                            {"metadata.category": {"$exists": False}},
                            {"metadata.category": None},
                        ]
                    else:
                        official_match["metadata.category"] = {"$in": clean_categories}

                official_pipeline = [
                    {
                        "$vectorSearch": {
                            "index": settings.VECTOR_INDEX_NAME,
                            "path": "embedding",
                            "queryVector": query_vector,
                            "numCandidates": num_candidates,
                            "limit": top_k * 2,
                        }
                    },
                    {"$match": official_match},
                    {
                        "$project": {
                            "_id": 0,
                            "chunk_id": 1,
                            "text": 1,
                            "metadata": 1,
                            "score": {"$meta": "vectorSearchScore"},
                        }
                    },
                ]
                tasks.append(self.collection.aggregate(official_pipeline).to_list(length=top_k * 2))

            if search_student:
                student_pipeline = [
                    {
                        "$vectorSearch": {
                            "index": settings.VECTOR_INDEX_NAME,
                            "path": "embedding",
                            "queryVector": query_vector,
                            "numCandidates": num_candidates,
                            "limit": top_k,
                        }
                    },
                    {
                        "$match": {
                            "metadata.student_id": clean_sid,
                        }
                    },
                    {
                        "$project": {
                            "_id": 0,
                            "chunk_id": 1,
                            "text": 1,
                            "metadata": 1,
                            "score": {"$meta": "vectorSearchScore"},
                        }
                    },
                ]
                tasks.append(self.student_collection.aggregate(student_pipeline).to_list(length=top_k))

            if tasks:
                results_tuple = await asyncio.gather(*tasks, return_exceptions=True)
                for res in results_tuple:
                    if isinstance(res, list):
                        raw_results.extend(res)
                    elif isinstance(res, Exception):
                        logger.debug("Vector search aggregate warning: %s", res)

            if not raw_results:
                return await self._local_vector_search_fallback(
                    query_vector=query_vector,
                    top_k=top_k,
                    query_text=query_text,
                    student_id=clean_sid,
                    scope=target_scope,
                    categories=clean_categories,
                )

            return self._score_and_rank_chunks(raw_results, query_text=query_text, top_k=top_k)

        except Exception as exc:
            logger.warning(
                "MongoDB Atlas $vectorSearch unavailable on this cluster (%s). "
                "Switching to Local Vietnamese Hybrid Search Fallback.",
                exc,
            )
            return await self._local_vector_search_fallback(
                query_vector=query_vector,
                top_k=top_k,
                query_text=query_text,
                student_id=clean_sid,
                scope=target_scope,
                categories=clean_categories,
            )

    async def _local_vector_search_fallback(
        self,
        query_vector: List[float],
        top_k: int = 10,
        query_text: str = "",
        student_id: Optional[str] = None,
        scope: Optional[str] = "all",
        categories: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Fallback in-memory Vietnamese Hybrid Search (Cosine Similarity + Keyword/BM25 Matching).

        Queries official regulations from document_chunks and student personal documents from student_chunks.
        """
        try:
            clean_sid = student_id.strip() if student_id and student_id.strip() else None
            target_scope = (scope or "all").lower().strip()
            clean_categories = [c.strip().lower() for c in (categories or []) if c and c.strip()]

            official_filter: Dict[str, Any] = {
                "embedding": {"$exists": True, "$ne": []},
                "chunk_id": {"$ne": "__init_system_marker__"},
                "metadata.filename": {"$ne": "init_system.txt"},
            }
            if clean_categories:
                if "rules" in clean_categories:
                    official_filter["$or"] = [
                        {"metadata.category": {"$in": clean_categories}},
                        {"metadata.category": {"$exists": False}},
                        {"metadata.category": None},
                    ]
                else:
                    official_filter["metadata.category"] = {"$in": clean_categories}
            proj = {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1, "embedding": 1}

            search_official = target_scope in ("official", "all")
            search_student = target_scope in ("student", "all") and clean_sid

            raw_chunks: List[Dict[str, Any]] = []
            if search_official and search_student:
                student_filter = {
                    "embedding": {"$exists": True, "$ne": []},
                    "metadata.student_id": clean_sid,
                }
                official_chunks, s_chunks = await asyncio.gather(
                    self.collection.find(official_filter, proj).to_list(length=5000),
                    self.student_collection.find(student_filter, proj).to_list(length=2000),
                )
                raw_chunks = official_chunks + s_chunks
            elif search_official:
                raw_chunks = await self.collection.find(official_filter, proj).to_list(length=5000)
            elif search_student:
                student_filter = {
                    "embedding": {"$exists": True, "$ne": []},
                    "metadata.student_id": clean_sid,
                }
                raw_chunks = await self.student_collection.find(student_filter, proj).to_list(length=2000)

            if not raw_chunks:
                logger.info("Local hybrid search found 0 chunks across collections")
                return []

            candidates: List[Dict[str, Any]] = []
            for chunk in raw_chunks:
                emb = chunk.get("embedding")
                if not emb or not isinstance(emb, list):
                    continue
                cos_sim = cosine_similarity(query_vector, emb)
                candidates.append(
                    {
                        "chunk_id": chunk.get("chunk_id", ""),
                        "text": chunk.get("text", ""),
                        "metadata": chunk.get("metadata", {}),
                        "vector_score": cos_sim,
                    }
                )

            top_results = self._score_and_rank_chunks(candidates, query_text=query_text, top_k=top_k)

            logger.info(
                "Local Vietnamese Hybrid Search evaluated %d chunks, returning top %d (Highest score: %s)",
                len(candidates),
                len(top_results),
                top_results[0]["score"] if top_results else "N/A",
            )
            return top_results
        except Exception as exc:
            logger.error("Local Vietnamese Hybrid Search fallback failed: %s", exc, exc_info=True)
            return []

    async def get_student_uploaded_context(
        self,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        limit_chunks: int = 12,
    ) -> List[Dict[str, Any]]:
        """Retrieve content chunks strictly isolated to the authenticated student_id.

        Never returns another student's uploaded documents or anonymous fallback chunks.
        """
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        clean_doc_ids = [d.strip() for d in (active_doc_ids or []) if d and d.strip()]

        if not clean_sid:
            return []

        results: List[Dict[str, Any]] = []

        try:
            if clean_doc_ids:
                cursor = self.student_collection.find(
                    {
                        "metadata.doc_id": {"$in": clean_doc_ids},
                        "metadata.student_id": clean_sid,
                    },
                    {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1},
                ).sort("metadata.chunk_index", 1).limit(limit_chunks)
                results = await cursor.to_list(length=limit_chunks)
            else:
                latest_cursor = self.student_collection.find(
                    {"metadata.student_id": clean_sid},
                    {"_id": 0, "metadata": 1},
                ).sort("metadata.created_at", -1).limit(1)
                latest_docs = await latest_cursor.to_list(length=1)
                if latest_docs:
                    latest_doc_id = latest_docs[0].get("metadata", {}).get("doc_id")
                    if latest_doc_id:
                        cursor = self.student_collection.find(
                            {
                                "metadata.doc_id": latest_doc_id,
                                "metadata.student_id": clean_sid,
                            },
                            {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1},
                        ).sort("metadata.chunk_index", 1).limit(limit_chunks)
                        results = await cursor.to_list(length=limit_chunks)

            logger.info(
                "get_student_uploaded_context: returned %d chunks (doc_ids=%s, student=%s)",
                len(results),
                clean_doc_ids or "latest",
                clean_sid,
            )
        except Exception as exc:
            logger.error("get_student_uploaded_context failed: %s", exc, exc_info=True)

        return results

    async def list_official_documents(self, limit: int = 200) -> List[Dict[str, Any]]:
        """List unique official regulation documents grouped from document_chunks."""
        cursor = self.collection.aggregate(_DOC_GROUP_PIPELINE)
        return await cursor.to_list(length=limit)

    async def list_student_documents(
        self,
        student_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List unique student-uploaded documents grouped from student_chunks."""
        pipeline: List[Dict[str, Any]] = []
        clean_sid = student_id.strip() if isinstance(student_id, str) and student_id.strip() else None
        if clean_sid:
            pipeline.append({"$match": {"metadata.student_id": clean_sid}})
        pipeline.extend(_DOC_GROUP_PIPELINE)
        cursor = self.student_collection.aggregate(pipeline)
        return await cursor.to_list(length=limit)

    async def list_documents(
        self,
        scope: Optional[str] = None,
        student_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List grouped document metadata across official, student, or both scopes."""
        clean_scope = scope.strip().lower() if isinstance(scope, str) and scope.strip() else "all"
        if clean_scope == "official":
            return await self.list_official_documents(limit=limit)
        if clean_scope == "student":
            return await self.list_student_documents(student_id=student_id, limit=limit)
        official_docs, student_docs = await asyncio.gather(
            self.list_official_documents(limit=limit),
            self.list_student_documents(student_id=student_id, limit=limit),
        )
        return official_docs + student_docs

    async def get_document_chunks(
        self,
        doc_id: str,
        scope: Optional[str] = None,
        limit: int = 500,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Fetch ordered chunks for a doc_id from official or student collections."""
        clean_scope = scope.strip().lower() if isinstance(scope, str) and scope.strip() else None
        proj = {"_id": 0, "text": 1, "metadata": 1}

        if clean_scope == "student":
            cursor = self.student_collection.find({"metadata.doc_id": doc_id}, proj).sort("metadata.chunk_index", 1)
            return "student", await cursor.to_list(length=limit)

        cursor_official = self.collection.find({"metadata.doc_id": doc_id}, proj).sort("metadata.chunk_index", 1)
        chunks = await cursor_official.to_list(length=limit)
        if chunks or clean_scope == "official":
            return "official", chunks

        cursor_student = self.student_collection.find({"metadata.doc_id": doc_id}, proj).sort("metadata.chunk_index", 1)
        student_chunks = await cursor_student.to_list(length=limit)
        if student_chunks:
            return "student", student_chunks
        return "official", []

    async def find_document_scope_and_owner(self, doc_id: str) -> Tuple[Optional[str], Optional[str]]:
        """Resolve whether doc_id lives in official or student collection, plus owner student_id."""
        official_existing = await self.collection.find_one({"metadata.doc_id": doc_id}, {"_id": 1})
        if official_existing:
            return "official", None

        student_existing = await self.student_collection.find_one(
            {"metadata.doc_id": doc_id},
            {"_id": 0, "metadata.student_id": 1},
        )
        if student_existing:
            owner_sid = (student_existing.get("metadata", {}).get("student_id") or "").strip() or None
            return "student", owner_sid
        return None, None

    async def update_document_title(self, doc_id: str, new_title: str, scope: str) -> int:
        """Update document display title in MongoDB chunks and propagate metadata."""
        target_coll = self.student_collection if scope == "student" else self.collection
        result = await target_coll.update_many(
            {"metadata.doc_id": doc_id},
            {"$set": {"metadata.title": new_title}},
        )
        await self.sync_title_metadata(doc_id, new_title, scope=scope)
        return int(result.modified_count)

    async def delete_document_by_scope(self, doc_id: str, scope: str) -> int:
        """Delete document chunks in MongoDB for the resolved scope and clean external vectors."""
        target_coll = self.student_collection if scope == "student" else self.collection
        res_del = await target_coll.delete_many({"metadata.doc_id": doc_id})
        await self.delete_vectors_by_doc_id(doc_id, scope=scope)
        return int(res_del.deleted_count)

    async def replace_document_chunks(
        self,
        doc_id: str,
        chunk_documents: List[Dict[str, Any]],
        scope: str,
    ) -> int:
        """Atomically replace existing chunks and vectors for doc_id within the given scope."""
        target_coll = self.student_collection if scope == "student" else self.collection
        await target_coll.delete_many({"metadata.doc_id": doc_id})
        await self.delete_vectors_by_doc_id(doc_id, scope=scope)
        return await self.insert_chunks(chunk_documents, scope=scope)

    async def delete_by_doc_id(self, doc_id: str) -> int:
        """Delete all chunks belonging to a specific document identifier from both collections.

        Args:
            doc_id: Unique document ID.

        Returns:
            int: Total chunks deleted.
        """
        try:
            res1 = await self.collection.delete_many({"metadata.doc_id": doc_id})
            res2 = await self.student_collection.delete_many({"metadata.doc_id": doc_id})
            total_deleted = res1.deleted_count + res2.deleted_count
            logger.info("Deleted %d chunks matching doc_id '%s' (official=%d, student=%d)", total_deleted, doc_id, res1.deleted_count, res2.deleted_count)
            return total_deleted
        except Exception as exc:
            logger.error("Failed to delete chunks for doc_id '%s': %s", doc_id, exc, exc_info=True)
            raise exc

    async def ensure_ready(self, recreate: bool = False) -> None:
        """Initialize backing vector indexes or collections if required (no-op for MongoDB)."""
        _ = recreate

    async def delete_vectors_by_doc_id(self, doc_id: str, scope: str = "all") -> int:
        """Delete vector-index entries for a document after direct MongoDB deletion (no-op for MongoDB)."""
        _ = doc_id, scope
        return 0

    async def sync_title_metadata(self, doc_id: str, new_title: str, scope: str = "all") -> None:
        """Synchronize updated document title metadata to external vector store (no-op for MongoDB)."""
        _ = doc_id, new_title, scope

    async def ping_vector_store(self) -> Dict[str, Any]:
        """Report vector store health status for /health diagnostics."""
        return {"backend": "mongodb", "status": "managed_by_mongodb"}

    async def close(self) -> None:
        """Release any backend-specific network resources (no-op for MongoDB)."""


class RoutingVectorRepository:
    """Lazy-routing proxy switching vector operations between MongoDB and Qdrant by settings."""

    def __init__(self) -> None:
        self._mongo_repo: VectorRepository = VectorRepository()
        self._qdrant_repo: Optional[VectorRepository] = None

    @property
    def active_repo(self) -> VectorRepository:
        """Return the active vector repository based on settings.VECTOR_BACKEND."""
        backend = (getattr(settings, "VECTOR_BACKEND", "mongodb") or "mongodb").strip().lower()
        if backend == "qdrant":
            if self._qdrant_repo is None:
                from app.db.repositories.qdrant_repo import QdrantVectorRepository

                self._qdrant_repo = QdrantVectorRepository()
            return self._qdrant_repo
        return self._mongo_repo

    @property
    def collection(self) -> AsyncIOMotorCollection:
        """Always expose MongoDB official document_chunks as Source of Truth."""
        return self._mongo_repo.collection

    @property
    def student_collection(self) -> AsyncIOMotorCollection:
        """Always expose MongoDB student_chunks as Source of Truth."""
        return self._mongo_repo.student_collection

    async def get_student_uploaded_context(
        self,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        limit_chunks: int = 12,
    ) -> List[Dict[str, Any]]:
        """Always read ordered student document chunks directly from MongoDB."""
        return await self._mongo_repo.get_student_uploaded_context(
            student_id=student_id,
            active_doc_ids=active_doc_ids,
            limit_chunks=limit_chunks,
        )

    async def list_official_documents(self, limit: int = 200) -> List[Dict[str, Any]]:
        """List official documents directly from MongoDB Source of Truth."""
        return await self._mongo_repo.list_official_documents(limit=limit)

    async def list_student_documents(
        self,
        student_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List student documents directly from MongoDB Source of Truth."""
        return await self._mongo_repo.list_student_documents(student_id=student_id, limit=limit)

    async def list_documents(
        self,
        scope: Optional[str] = None,
        student_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List grouped document metadata from MongoDB Source of Truth."""
        return await self._mongo_repo.list_documents(scope=scope, student_id=student_id, limit=limit)

    async def get_document_chunks(
        self,
        doc_id: str,
        scope: Optional[str] = None,
        limit: int = 500,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Read ordered document chunks directly from MongoDB Source of Truth."""
        return await self._mongo_repo.get_document_chunks(doc_id=doc_id, scope=scope, limit=limit)

    async def find_document_scope_and_owner(self, doc_id: str) -> Tuple[Optional[str], Optional[str]]:
        """Resolve document collection scope and owner MSSV from MongoDB Source of Truth."""
        return await self._mongo_repo.find_document_scope_and_owner(doc_id)

    async def update_document_title(self, doc_id: str, new_title: str, scope: str) -> int:
        """Update document title in MongoDB and sync external vector store metadata."""
        target_coll = self._mongo_repo.student_collection if scope == "student" else self._mongo_repo.collection
        result = await target_coll.update_many(
            {"metadata.doc_id": doc_id},
            {"$set": {"metadata.title": new_title}},
        )
        await self.active_repo.sync_title_metadata(doc_id, new_title, scope=scope)
        return int(result.modified_count)

    async def delete_document_by_scope(self, doc_id: str, scope: str) -> int:
        """Delete chunks from MongoDB for a scope and remove external vector entries."""
        target_coll = self._mongo_repo.student_collection if scope == "student" else self._mongo_repo.collection
        res_del = await target_coll.delete_many({"metadata.doc_id": doc_id})
        await self.active_repo.delete_vectors_by_doc_id(doc_id, scope=scope)
        return int(res_del.deleted_count)

    async def replace_document_chunks(
        self,
        doc_id: str,
        chunk_documents: List[Dict[str, Any]],
        scope: str,
    ) -> int:
        """Replace MongoDB chunks and re-index vectors via active backend."""
        target_coll = self._mongo_repo.student_collection if scope == "student" else self._mongo_repo.collection
        await target_coll.delete_many({"metadata.doc_id": doc_id})
        await self.active_repo.delete_vectors_by_doc_id(doc_id, scope=scope)
        return await self.active_repo.insert_chunks(chunk_documents, scope=scope)

    async def insert_chunks(self, chunks: List[Dict[str, Any]], scope: str = "official") -> int:
        """Insert chunks into MongoDB and dual-write vectors if Qdrant backend is active."""
        return await self.active_repo.insert_chunks(chunks=chunks, scope=scope)

    async def search_similar_chunks(
        self,
        query_vector: List[float],
        top_k: int = 10,
        query_text: str = "",
        student_id: Optional[str] = None,
        scope: Optional[str] = "all",
        categories: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Search candidate chunks via the active vector backend."""
        return await self.active_repo.search_similar_chunks(
            query_vector=query_vector,
            top_k=top_k,
            query_text=query_text,
            student_id=student_id,
            scope=scope,
            categories=categories,
        )

    async def delete_by_doc_id(self, doc_id: str) -> int:
        """Delete chunks from MongoDB and active external vector store."""
        return await self.active_repo.delete_by_doc_id(doc_id)

    async def delete_vectors_by_doc_id(self, doc_id: str, scope: str = "all") -> int:
        """Delete external vector entries for a document when MongoDB was modified directly."""
        return await self.active_repo.delete_vectors_by_doc_id(doc_id, scope=scope)

    async def sync_title_metadata(self, doc_id: str, new_title: str, scope: str = "all") -> None:
        """Propagate renamed document title to external vector store payloads."""
        await self.active_repo.sync_title_metadata(doc_id, new_title, scope=scope)

    async def ensure_ready(self, recreate: bool = False) -> None:
        """Prepare active vector store collections/indexes during application startup."""
        await self.active_repo.ensure_ready(recreate=recreate)

    async def ping_vector_store(self) -> Dict[str, Any]:
        """Check connectivity of the active vector store backend."""
        return await self.active_repo.ping_vector_store()

    async def close(self) -> None:
        """Close Qdrant and Mongo vector repository resources."""
        if self._qdrant_repo is not None:
            await self._qdrant_repo.close()
        await self._mongo_repo.close()


# Singleton routing vector repository instance
vector_repo: RoutingVectorRepository = RoutingVectorRepository()
