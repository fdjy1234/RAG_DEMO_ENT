"""CLI tool runnable inside rag-service container to sync insurance policy clauses by UID."""

from __future__ import annotations

import argparse
import sys
import time

from app.config import get_settings
from app.models.schemas import InsuranceSyncJobStatus, InsuranceSyncRequest
from app.services.insurance_sync import InsuranceSyncManager
from app.services.rag_engine import RagEngine
from app.services.vector_store import VectorStoreService


def _print_progress(status: InsuranceSyncJobStatus) -> None:
    print(
        f"[{status.phase}] {status.status} | "
        f"pages={status.scanned_pages}/{status.total_pages} "
        f"products={status.total_products} | "
        f"dl={status.downloaded_count} skip_dl={status.already_downloaded_count} "
        f"no_clause={status.no_clause_count} dl_err={status.download_failed_count} | "
        f"ing={status.ingested_count} skip_ing={status.skipped_ingest_count} "
        f"ing_err={status.ingest_failed_count} chunks={status.total_chunks} | "
        f"{status.current_item}",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="下載保險業公開資訊觀測站保單條款並匯入 Qdrant RAG 資料庫"
    )
    parser.add_argument("--uid", help="8 碼公司統編，例如 03458403")
    parser.add_argument("--company-type", choices=["auto", "property", "life"], default="auto")
    parser.add_argument(
        "--mode",
        choices=["download_and_ingest", "download_only", "ingest_only"],
        default="download_and_ingest",
    )
    parser.add_argument("--dept-id", default="general")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--max-products", type=int, default=None)
    parser.add_argument("--force-redownload", action="store_true")
    parser.add_argument("--force-reingest", action="store_true")
    parser.add_argument("--parser-mode", choices=["auto", "fast", "docling"], default="auto")
    parser.add_argument("--list-companies", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    vs = VectorStoreService(settings=settings)
    engine = RagEngine(settings=settings, vector_store_service=vs)
    manager = InsuranceSyncManager(settings=settings, rag_engine=engine)

    if args.list_companies:
        companies = manager.list_companies()
        for c in companies:
            print(f"{c.uid}\t{c.company_type}\t{c.name}")
        return 0

    if not args.uid:
        parser.error("請指定 --uid 或使用 --list-companies")

    req = InsuranceSyncRequest(
        uid=args.uid,
        company_type=args.company_type,
        dept_id=args.dept_id,
        mode=args.mode,
        concurrency=args.concurrency,
        force_redownload=args.force_redownload,
        force_reingest=args.force_reingest,
        max_pages=args.max_pages,
        max_products=args.max_products,
        parser_mode=args.parser_mode,
    )

    last_print = [0.0]

    def _throttled(status: InsuranceSyncJobStatus) -> None:
        now = time.monotonic()
        if status.status in {"completed", "failed", "cancelled"} or (now - last_print[0]) >= 2.0:
            last_print[0] = now
            _print_progress(status)

    final = manager.run_job_sync(req, on_progress=_throttled)
    _print_progress(final)
    if final.recent_errors:
        print("\nRecent errors:", file=sys.stderr)
        for err in final.recent_errors[-10:]:
            print(f"  - {err}", file=sys.stderr)
    return 0 if final.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
