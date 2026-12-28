"""Zero-dependency host CLI to trigger and monitor insurance clause sync via rag-service API.

Usage examples:
  py scripts/sync_insurance_clauses.py --list-companies
  py scripts/sync_insurance_clauses.py --uid 03458403 --max-products 10
  py scripts/sync_insurance_clauses.py --uid 03458403 --concurrency 6
  py scripts/sync_insurance_clauses.py --uid 03458403 --status-only
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def _http_json(method: str, url: str, payload: dict | None = None, timeout: int = 60) -> dict | list:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} from {url}: {body}") from exc


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="呼叫本地 rag-service API，依公司統編下載保險條款並匯入 RAG 資料庫"
    )
    parser.add_argument("--api-base", default="http://localhost:8000", help="rag-service API URL")
    parser.add_argument("--uid", help="8 碼公司統編，例如 03458403 (新光產物)")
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
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--list-companies", action="store_true")
    parser.add_argument("--status-only", action="store_true")
    args = parser.parse_args()

    base = args.api_base.rstrip("/")

    if args.list_companies:
        companies = _http_json("GET", f"{base}/api/v1/insurance/companies")
        for c in companies:
            print(f"{c['uid']}\t{c['company_type']}\t{c['name']}")
        return 0

    if not args.uid:
        parser.error("請指定 --uid，或使用 --list-companies")

    if args.status_only:
        summary = _http_json("GET", f"{base}/api/v1/insurance/companies/{args.uid}/status")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    payload = {
        "uid": args.uid,
        "company_type": args.company_type,
        "dept_id": args.dept_id,
        "mode": args.mode,
        "concurrency": args.concurrency,
        "force_redownload": args.force_redownload,
        "force_reingest": args.force_reingest,
        "max_pages": args.max_pages,
        "max_products": args.max_products,
        "parser_mode": args.parser_mode,
    }
    job = _http_json("POST", f"{base}/api/v1/insurance/sync", payload=payload)
    job_id = job["job_id"]
    print(f"Started job: {job_id} (UID={args.uid}, mode={args.mode})", flush=True)

    last_line = ""
    while True:
        time.sleep(args.poll_seconds)
        st = _http_json("GET", f"{base}/api/v1/insurance/jobs/{job_id}")
        line = (
            f"[{st['phase']}] {st['status']} | "
            f"pages={st['scanned_pages']}/{st['total_pages']} "
            f"products={st['total_products']} | "
            f"dl={st['downloaded_count']} skip_dl={st['already_downloaded_count']} "
            f"no_clause={st['no_clause_count']} dl_err={st['download_failed_count']} | "
            f"ing={st['ingested_count']} skip_ing={st['skipped_ingest_count']} "
            f"ing_err={st['ingest_failed_count']} chunks={st['total_chunks']} | "
            f"{st['current_item']}"
        )
        if line != last_line:
            print(line, flush=True)
            last_line = line
        if st["status"] in {"completed", "failed", "cancelled"}:
            print("\n=== FINAL SUMMARY ===", flush=True)
            summary = _http_json("GET", f"{base}/api/v1/insurance/companies/{args.uid}/status")
            print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
            if st.get("recent_errors"):
                print("\nRecent errors:", file=sys.stderr)
                for err in st["recent_errors"][-10:]:
                    print(f"  - {err}", file=sys.stderr)
            return 0 if st["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
