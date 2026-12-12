"""Pure-Python local hybrid reranker combining cosine similarity and Vietnamese keyword/legal boost."""
from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Dict, List, Pattern, Tuple

from app.core.logging import get_logger, log_latency

logger = get_logger(__name__)

_VI_STOPWORDS: frozenset[str] = frozenset(
    {
        "là", "gì", "như", "thế", "nào", "ở", "tại", "cho", "các", "của", "và",
        "khi", "có", "được", "bị", "xin", "hãy", "em", "tôi", "tớ", "mình", "cậu",
        "bạn", "hỏi", "với", "những", "đến", "từ", "trong", "theo", "về", "một",
        "này", "đó", "ra", "sao", "bởi", "thì", "nhé", "nha", "ạ", "ơi", "không",
        "bao", "nhiêu",
    }
)

_RE_WHITESPACE: Pattern[str] = re.compile(r"\s+")
_RE_WORD: Pattern[str] = re.compile(r"\b[\w\d_]+\b")
_RE_ARTICLE: Pattern[str] = re.compile(r"\bdieu\s+(\d+[a-z]?)\b", re.IGNORECASE)
_RE_CLAUSE: Pattern[str] = re.compile(r"\bkhoan\s+(\d+)\b", re.IGNORECASE)
_RE_CHAPTER: Pattern[str] = re.compile(r"\bchuong\s+([ivxlcdm]+|\d+)\b", re.IGNORECASE)


def _normalize_text(text: str) -> str:
    """Lowercase text and collapse repeated whitespace into single spaces."""
    if not text:
        return ""
    return _RE_WHITESPACE.sub(" ", text.strip().lower())


def _strip_accents(text: str) -> str:
    """Fold Vietnamese diacritics (including đ/Đ) to ASCII-friendly characters."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


# Keep "thi" and "do" out of folded stopwords so unaccented academic queries
# like "thi cuoi ky" or "do an tot nghiep" retain meaningful terms.
_FOLDED_VI_STOPWORDS: frozenset[str] = frozenset(
    _strip_accents(w) for w in _VI_STOPWORDS
) - {"thi", "do"}


def _tokenize(text: str, stopwords: frozenset[str]) -> List[str]:
    """Extract unique content tokens (len >= 2) while preserving first-seen order."""
    seen: set[str] = set()
    tokens: List[str] = []
    for raw_word in _RE_WORD.findall(text):
        if len(raw_word) < 2 or raw_word in stopwords or raw_word in seen:
            continue
        seen.add(raw_word)
        tokens.append(raw_word)
    return tokens


def _extract_bigrams(tokens: List[str]) -> List[str]:
    """Build ordered unique consecutive 2-word phrases from a token list."""
    seen: set[str] = set()
    bigrams: List[str] = []
    for idx in range(len(tokens) - 1):
        bg = f"{tokens[idx]} {tokens[idx + 1]}"
        if bg not in seen:
            seen.add(bg)
            bigrams.append(bg)
    return bigrams


def _dedupe_preserve_order(items: List[str]) -> List[str]:
    """Return unique strings preserving their original order."""
    seen: set[str] = set()
    result: List[str] = []
    for item in items:
        norm = item.lower()
        if norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


@dataclass(frozen=True)
class _QueryContext:
    """Precompiled token, bigram, and Vietnamese legal-citation patterns for a query."""

    accented_tokens: List[str]
    folded_tokens: List[str]
    accented_token_patterns: List[Pattern[str]]
    folded_token_patterns: List[Pattern[str]]
    folded_bigram_patterns: List[Pattern[str]]
    article_patterns: List[Pattern[str]]
    clause_patterns: List[Tuple[Pattern[str], Pattern[str]]]
    chapter_patterns: List[Pattern[str]]


def _build_query_context(clean_query: str) -> _QueryContext:
    """Precompile query tokens and Vietnamese legal citation patterns once per query."""
    norm_query = _normalize_text(clean_query)
    folded_query = _strip_accents(norm_query)

    accented_tokens = _tokenize(norm_query, _VI_STOPWORDS)
    folded_tokens = _tokenize(folded_query, _FOLDED_VI_STOPWORDS)
    folded_bigrams = _extract_bigrams(folded_tokens)

    accented_token_patterns = [
        re.compile(r"(?<!\w)" + re.escape(tok) + r"(?!\w)") for tok in accented_tokens
    ]
    folded_token_patterns = [
        re.compile(r"(?<!\w)" + re.escape(tok) + r"(?!\w)") for tok in folded_tokens
    ]
    folded_bigram_patterns = [
        re.compile(r"(?<!\w)" + re.escape(bg) + r"(?!\w)") for bg in folded_bigrams
    ]

    articles = _dedupe_preserve_order(_RE_ARTICLE.findall(folded_query))
    clauses = _dedupe_preserve_order(_RE_CLAUSE.findall(folded_query))
    chapters = _dedupe_preserve_order(_RE_CHAPTER.findall(folded_query))

    article_patterns = [
        re.compile(r"\bdieu\s+" + re.escape(num) + r"\b") for num in articles
    ]
    clause_patterns = [
        (
            re.compile(r"\bkhoan\s+" + re.escape(num) + r"\b"),
            re.compile(r"(?:^|\n)\s*" + re.escape(num) + r"\.\s+"),
        )
        for num in clauses
    ]
    chapter_patterns = [
        re.compile(r"\bchuong\s+" + re.escape(ch) + r"\b") for ch in chapters
    ]

    return _QueryContext(
        accented_tokens=accented_tokens,
        folded_tokens=folded_tokens,
        accented_token_patterns=accented_token_patterns,
        folded_token_patterns=folded_token_patterns,
        folded_bigram_patterns=folded_bigram_patterns,
        article_patterns=article_patterns,
        clause_patterns=clause_patterns,
        chapter_patterns=chapter_patterns,
    )


def _extract_cosine_similarity(chunk: Dict[str, Any]) -> float:
    """Read raw cosine/vector similarity from a candidate chunk, clamped to [0.0, 1.0]."""
    raw = chunk.get("cosine_score")
    if raw is None:
        raw = chunk.get("vector_score")
    if raw is None:
        raw = chunk.get("score", 0.0)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if val != val:
        return 0.0
    return min(1.0, max(0.0, val))


def _compute_keyword_boost(qctx: _QueryContext, chunk: Dict[str, Any]) -> float:
    """Compute keyword and Vietnamese legal-structure boost score in [0.0, 1.0]."""
    meta = chunk.get("metadata") if isinstance(chunk.get("metadata"), dict) else {}
    raw_text = str(chunk.get("text") or chunk.get("content") or "")

    meta_title_norm = _normalize_text(str(meta.get("title") or ""))
    meta_article_norm = _normalize_text(str(meta.get("article") or ""))
    meta_clause_norm = _normalize_text(str(meta.get("clause") or ""))
    meta_section_norm = _normalize_text(str(meta.get("section_path") or ""))

    first_line = next((ln.strip() for ln in raw_text.splitlines() if ln.strip()), "")
    first_line_folded = _strip_accents(_normalize_text(first_line))

    meta_title_folded = _strip_accents(meta_title_norm)
    meta_article_folded = _strip_accents(meta_article_norm)
    meta_clause_folded = _strip_accents(meta_clause_norm)
    meta_section_folded = _strip_accents(meta_section_norm)

    body_norm = _normalize_text(raw_text)
    body_folded = _strip_accents(body_norm)

    heading_folded = " ".join(
        part
        for part in (
            meta_title_folded,
            meta_article_folded,
            meta_clause_folded,
            meta_section_folded,
            first_line_folded,
        )
        if part
    )
    full_folded = f"{heading_folded} {body_folded}".strip()
    full_norm = " ".join(
        part
        for part in (
            meta_title_norm,
            meta_article_norm,
            meta_clause_norm,
            meta_section_norm,
            body_norm,
        )
        if part
    )

    boost = 0.0

    # 1. Exact Article (Điều N) match: metadata/heading carries higher weight than body mention
    if qctx.article_patterns:
        if any(
            pat.search(meta_article_folded) or pat.search(first_line_folded)
            for pat in qctx.article_patterns
        ):
            boost += 0.38
        elif any(pat.search(body_folded) for pat in qctx.article_patterns):
            boost += 0.15

    # 2. Exact Clause (Khoản M) match
    if qctx.clause_patterns:
        if any(
            cls_pat.search(meta_clause_folded) or cls_pat.search(first_line_folded)
            for cls_pat, _ in qctx.clause_patterns
        ):
            boost += 0.22
        elif any(
            cls_pat.search(body_folded) or numbered_pat.search(raw_text)
            for cls_pat, numbered_pat in qctx.clause_patterns
        ):
            boost += 0.10

    # 3. Exact Chapter (Chương Z) match
    if qctx.chapter_patterns:
        if any(
            pat.search(heading_folded) or pat.search(body_folded)
            for pat in qctx.chapter_patterns
        ):
            boost += 0.08

    # 4. Title / section heading overlap
    if qctx.folded_token_patterns and heading_folded:
        heading_token_hits = sum(
            1 for pat in qctx.folded_token_patterns if pat.search(heading_folded)
        )
        boost += 0.16 * (heading_token_hits / len(qctx.folded_token_patterns))

    if qctx.folded_bigram_patterns and heading_folded:
        heading_bigram_hits = sum(
            1 for pat in qctx.folded_bigram_patterns if pat.search(heading_folded)
        )
        boost += 0.06 * (heading_bigram_hits / len(qctx.folded_bigram_patterns))

    # 5. Full text + metadata keyword and phrase overlap
    if qctx.folded_token_patterns and full_folded:
        full_token_hits = sum(
            1 for pat in qctx.folded_token_patterns if pat.search(full_folded)
        )
        boost += 0.42 * (full_token_hits / len(qctx.folded_token_patterns))

    if qctx.folded_bigram_patterns and full_folded:
        full_bigram_hits = sum(
            1 for pat in qctx.folded_bigram_patterns if pat.search(full_folded)
        )
        boost += 0.22 * (full_bigram_hits / len(qctx.folded_bigram_patterns))

    # Exact Vietnamese diacritic tie-breaker
    if qctx.accented_token_patterns and full_norm:
        accent_hits = sum(
            1 for pat in qctx.accented_token_patterns if pat.search(full_norm)
        )
        boost += 0.04 * (accent_hits / len(qctx.accented_token_patterns))

    return min(1.0, max(0.0, boost))


class LocalHybridReranker:
    """Pure-Python reranker blending vector cosine similarity with Vietnamese legal keyword boost."""

    def __init__(self, cosine_weight: float = 0.45, keyword_weight: float = 0.55) -> None:
        self.cosine_weight = float(cosine_weight)
        self.keyword_weight = float(keyword_weight)

    async def rerank_chunks(
        self,
        query: str,
        chunks: List[Dict[str, Any]],
        top_n: int = 5,
    ) -> List[Dict[str, Any]]:
        """Rerank candidate chunks locally by cosine similarity plus Vietnamese legal/keyword boost.

        Args:
            query: User search question.
            chunks: Candidate chunk dictionaries returned by vector search.
            top_n: Maximum number of top-ranked chunks to return.

        Returns:
            List[Dict[str, Any]]: Fresh copies of top_n chunks ordered by descending relevance.
        """
        async with log_latency(
            stage="rerank",
            event="rerank_chunks",
            meta={
                "provider": "local_hybrid",
                "input_count": len(chunks) if chunks else 0,
                "top_n": top_n,
            },
        ) as log_meta:
            if not chunks or top_n <= 0:
                log_meta["provider"] = "skipped"
                log_meta["output_count"] = 0
                return []

            clean_query = (query or "").strip()
            if not clean_query:
                log_meta["provider"] = "skipped"
                truncated = [dict(c) for c in chunks[:top_n]]
                log_meta["output_count"] = len(truncated)
                return truncated

            qctx = _build_query_context(clean_query)
            scored_entries: List[Tuple[Tuple[float, float, float, int], Dict[str, Any]]] = []

            for idx, raw_chunk in enumerate(chunks):
                chunk = dict(raw_chunk)
                cosine_sim = _extract_cosine_similarity(chunk)
                kw_boost = _compute_keyword_boost(qctx, chunk)

                rerank_score = round(
                    min(
                        1.0,
                        max(0.0, self.cosine_weight * cosine_sim + self.keyword_weight * kw_boost),
                    ),
                    4,
                )
                if rerank_score >= 0.08:
                    final_score = round(0.65 + 0.34 * rerank_score, 4)
                else:
                    final_score = round(rerank_score, 4)

                chunk["original_score"] = chunk.get("score")
                chunk["cosine_score"] = round(cosine_sim, 4)
                chunk["keyword_boost"] = round(kw_boost, 4)
                chunk["rerank_score"] = rerank_score
                chunk["score"] = final_score
                if "kw_score" not in chunk or chunk["kw_score"] is None:
                    chunk["kw_score"] = round(kw_boost, 4)

                sort_key = (rerank_score, kw_boost, cosine_sim, -idx)
                scored_entries.append((sort_key, chunk))

            scored_entries.sort(key=lambda pair: pair[0], reverse=True)
            reranked_chunks = [entry[1] for entry in scored_entries[:top_n]]

            log_meta["output_count"] = len(reranked_chunks)
            logger.debug(
                "Local hybrid rerank reordered %d candidates down to %d",
                len(chunks),
                len(reranked_chunks),
            )
            return reranked_chunks


# Singleton instance
local_reranker = LocalHybridReranker()


async def rerank_chunks(
    query: str,
    chunks: List[Dict[str, Any]],
    top_n: int = 5,
) -> List[Dict[str, Any]]:
    """Convenience helper to rerank chunks using the local hybrid reranker."""
    return await local_reranker.rerank_chunks(query=query, chunks=chunks, top_n=top_n)
