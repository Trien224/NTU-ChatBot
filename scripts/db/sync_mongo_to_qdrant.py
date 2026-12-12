"""Idempotent CLI script syncing all MongoDB vector chunks to Qdrant."""
import argparse
import asyncio
from pathlib import Path
import sys
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database
from app.db.repositories.qdrant_repo import QdrantVectorRepository


async def _sync_collection(
    *,
    qdrant_repo: QdrantVectorRepository,
    mongo_coll: Any,
    is_student: bool,
    batch_size: int,
    recreate: bool,
) -> Dict[str, Any]:
    """Stream chunks from a single MongoDB collection and upsert into Qdrant."""
    qdrant_coll = await qdrant_repo.ensure_collection(is_student=is_student, recreate=recreate)
    mongo_total = await mongo_coll.count_documents({})

    projection = {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1, "embedding": 1}
    cursor = mongo_coll.find({}, projection).batch_size(batch_size)

    upserted = 0
    skipped = 0
    skipped_reasons: Dict[str, int] = {}
    batch: List[Dict[str, Any]] = []

    async for doc in cursor:
        batch.append(doc)
        if len(batch) >= batch_size:
            res = await qdrant_repo.upsert_chunks_to_qdrant(
                batch,
                is_student=is_student,
                batch_size=batch_size,
            )
            upserted += res["upserted"]
            skipped += res["skipped"]
            for reason, count in res.get("skipped_reasons", {}).items():
                skipped_reasons[reason] = skipped_reasons.get(reason, 0) + count
            batch.clear()

    if batch:
        res = await qdrant_repo.upsert_chunks_to_qdrant(
            batch,
            is_student=is_student,
            batch_size=batch_size,
        )
        upserted += res["upserted"]
        skipped += res["skipped"]
        for reason, count in res.get("skipped_reasons", {}).items():
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + count

    client = qdrant_repo._get_client()
    count_result = await client.count(collection_name=qdrant_coll, exact=True)
    qdrant_exact_count = int(getattr(count_result, "count", 0))

    return {
        "mongo_collection": mongo_coll.name,
        "qdrant_collection": qdrant_coll,
        "mongo_total": mongo_total,
        "upserted": upserted,
        "skipped": skipped,
        "skipped_reasons": skipped_reasons,
        "qdrant_exact_count": qdrant_exact_count,
    }


async def run_sync(batch_size: int = 100, recreate: bool = False) -> int:
    """Sync both official and student MongoDB chunk collections to Qdrant."""
    if batch_size <= 0:
        raise ValueError("--batch-size must be a positive integer.")

    print("=" * 72)
    print("  NTU-EDUBOT: SYNC MONGODB CHUNKS -> QDRANT")
    print("=" * 72)
    print(f"MongoDB Database : {settings.DB_NAME}")
    print(f"Qdrant URL       : {settings.QDRANT_URL}")
    print(f"Embedding Dim    : {settings.EMBEDDING_DIMENSION}")
    print(f"Batch Size       : {batch_size}")
    print(f"Recreate Target  : {recreate}")

    qdrant_repo = QdrantVectorRepository()
    try:
        await connect_to_mongo()
        db = get_database()

        official_coll = db[settings.VECTOR_COLLECTION]
        student_coll = db[getattr(settings, "STUDENT_VECTOR_COLLECTION", "student_chunks")]

        off_summary = await _sync_collection(
            qdrant_repo=qdrant_repo,
            mongo_coll=official_coll,
            is_student=False,
            batch_size=batch_size,
            recreate=recreate,
        )
        stu_summary = await _sync_collection(
            qdrant_repo=qdrant_repo,
            mongo_coll=student_coll,
            is_student=True,
            batch_size=batch_size,
            recreate=recreate,
        )

        print("-" * 72)
        for summary in (off_summary, stu_summary):
            print(
                f"[{summary['mongo_collection']} -> {summary['qdrant_collection']}] "
                f"mongo_total={summary['mongo_total']}, "
                f"upserted={summary['upserted']}, "
                f"skipped={summary['skipped']}, "
                f"qdrant_exact_count={summary['qdrant_exact_count']}"
            )
            if summary["skipped_reasons"]:
                print(f"  skipped_reasons: {summary['skipped_reasons']}")
        print("=" * 72)
        return 0
    finally:
        await qdrant_repo.close()
        await close_mongo_connection()


def parse_args() -> argparse.Namespace:
    """Parse CLI flags for Mongo-to-Qdrant sync."""
    parser = argparse.ArgumentParser(
        description="Idempotent sync of MongoDB document_chunks & student_chunks to Qdrant."
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=100,
        help="Number of chunks to upsert per Qdrant batch (default: 100).",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Delete and recreate target Qdrant collections before syncing.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = parse_args()
    raise SystemExit(asyncio.run(run_sync(batch_size=cli_args.batch_size, recreate=cli_args.recreate)))
