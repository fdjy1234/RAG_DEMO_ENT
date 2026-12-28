"""SQLite manifest store and background sync manager for insurance policy clauses."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from app.config import Settings
from app.models.schemas import (
    InsuranceCompanyItem,
    InsuranceCompanyManifestSummary,
    InsuranceSyncJobStatus,
    InsuranceSyncRequest,
)
from app.services.insurance_crawler import (
    DiscoveredProduct,
    InsuranceBureauCrawler,
)
from app.services.parser import SUPPORTED_EXTENSIONS
from app.services.rag_engine import RagEngine

logger = logging.getLogger(__name__)

_MAX_RECENT_ERRORS = 50


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def deterministic_clause_doc_id(uid: str, product_code: str, attachment_index: int = 0) -> str:
    """Return a stable UUID5 for an insurance clause document."""
    suffix = f":{attachment_index}" if attachment_index > 0 else ""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"ins-info:{uid}:{product_code}{suffix}"))


class InsuranceManifestStore:
    """Thread-safe SQLite manifest tracking downloaded and ingested clauses per company UID."""

    def __init__(self, base_dir: Path, uid: str) -> None:
        self.uid = uid
        self.company_dir = base_dir / uid
        self.files_dir = self.company_dir / "files"
        self.db_path = self.company_dir / "manifest.db"
        self.summary_path = self.company_dir / "summary.json"
        self.company_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS company_meta (
                    uid TEXT PRIMARY KEY,
                    company_name TEXT NOT NULL DEFAULT '',
                    company_type TEXT NOT NULL DEFAULT '',
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    total_products INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS clauses (
                    product_code TEXT PRIMARY KEY,
                    uid TEXT NOT NULL,
                    product_name TEXT NOT NULL DEFAULT '',
                    available_actions TEXT NOT NULL DEFAULT '[]',
                    source_url TEXT NOT NULL DEFAULT '',
                    download_status TEXT NOT NULL DEFAULT 'pending',
                    file_path TEXT,
                    filename TEXT,
                    file_ext TEXT,
                    file_size INTEGER,
                    file_sha256 TEXT,
                    extra_files_json TEXT NOT NULL DEFAULT '[]',
                    download_error TEXT,
                    downloaded_at TEXT,
                    ingest_status TEXT NOT NULL DEFAULT 'pending',
                    doc_id TEXT,
                    chunks_count INTEGER NOT NULL DEFAULT 0,
                    dept_id TEXT,
                    ingest_error TEXT,
                    ingested_at TEXT
                );
                """
            )
            conn.commit()

    def upsert_company_meta(
        self,
        company_name: str,
        company_type: str,
        total_pages: int | None = None,
        total_products: int | None = None,
    ) -> None:
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT total_pages, total_products FROM company_meta WHERE uid = ?",
                (self.uid,),
            ).fetchone()
            pages = total_pages if total_pages is not None else (int(row["total_pages"]) if row else 0)
            prods = (
                total_products
                if total_products is not None
                else (int(row["total_products"]) if row else 0)
            )
            conn.execute(
                """
                INSERT INTO company_meta (uid, company_name, company_type, total_pages, total_products, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    company_name = excluded.company_name,
                    company_type = excluded.company_type,
                    total_pages = excluded.total_pages,
                    total_products = excluded.total_products,
                    updated_at = excluded.updated_at
                """,
                (self.uid, company_name, company_type, pages, prods, now),
            )
            conn.commit()

    def get_company_meta(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM company_meta WHERE uid = ?",
                (self.uid,),
            ).fetchone()
            return dict(row) if row else {
                "uid": self.uid,
                "company_name": "",
                "company_type": "",
                "total_pages": 0,
                "total_products": 0,
                "updated_at": "",
            }

    def upsert_products(self, products: list[DiscoveredProduct]) -> None:
        if not products:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO clauses (product_code, uid, product_name, available_actions)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(product_code) DO UPDATE SET
                    product_name = excluded.product_name,
                    available_actions = excluded.available_actions
                """,
                [
                    (
                        p.product_code,
                        self.uid,
                        p.product_name,
                        json.dumps(list(p.available_actions)),
                    )
                    for p in products
                ],
            )
            conn.commit()

    def get_rows_for_download(
        self,
        *,
        force_redownload: bool = False,
        product_codes: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM clauses ORDER BY product_code").fetchall()]

        result: list[dict[str, Any]] = []
        for row in rows:
            if product_codes is not None and row["product_code"] not in product_codes:
                continue
            if force_redownload:
                result.append(row)
                continue
            status = row["download_status"]
            fpath = row.get("file_path")
            if status == "downloaded" and fpath and Path(fpath).is_file() and Path(fpath).stat().st_size > 0:
                continue
            result.append(row)
        return result

    def get_rows_for_ingest(
        self,
        *,
        dept_id: str,
        force_reingest: bool = False,
        product_codes: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (rows_to_ingest, already_ingested_count)."""
        with self._lock, self._connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM clauses WHERE download_status = 'downloaded' ORDER BY product_code"
                ).fetchall()
            ]

        to_ingest: list[dict[str, Any]] = []
        skipped = 0
        for row in rows:
            if product_codes is not None and row["product_code"] not in product_codes:
                continue
            ext = (row.get("file_ext") or "").lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue
            fpath = row.get("file_path")
            if not fpath or not Path(fpath).is_file():
                continue
            if (
                not force_reingest
                and row["ingest_status"] == "ingested"
                and row.get("dept_id") == dept_id
                and row.get("doc_id")
            ):
                skipped += 1
                continue
            to_ingest.append(row)
        return to_ingest, skipped

    def count_all_products(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM clauses").fetchone()
            return int(row["cnt"]) if row else 0

    def record_download_result(
        self,
        product_code: str,
        *,
        status: Literal["downloaded", "no_clause", "failed"],
        source_url: str,
        primary_file: dict[str, Any] | None = None,
        extra_files: list[dict[str, Any]] | None = None,
        error_message: str | None = None,
    ) -> None:
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            if status == "downloaded" and primary_file is not None:
                conn.execute(
                    """
                    UPDATE clauses SET
                        source_url = ?,
                        download_status = 'downloaded',
                        file_path = ?,
                        filename = ?,
                        file_ext = ?,
                        file_size = ?,
                        file_sha256 = ?,
                        extra_files_json = ?,
                        download_error = ?,
                        downloaded_at = ?
                    WHERE product_code = ?
                    """,
                    (
                        source_url,
                        primary_file["file_path"],
                        primary_file["filename"],
                        primary_file["file_ext"],
                        primary_file["file_size"],
                        primary_file["file_sha256"],
                        json.dumps(extra_files or [], ensure_ascii=False),
                        error_message,
                        now,
                        product_code,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE clauses SET
                        source_url = ?,
                        download_status = ?,
                        download_error = ?,
                        downloaded_at = ?
                    WHERE product_code = ?
                    """,
                    (source_url, status, error_message, now, product_code),
                )
            conn.commit()

    def record_ingest_result(
        self,
        product_code: str,
        *,
        status: Literal["ingested", "failed"],
        doc_id: str | None = None,
        chunks_count: int = 0,
        dept_id: str = "general",
        error_message: str | None = None,
    ) -> None:
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE clauses SET
                    ingest_status = ?,
                    doc_id = COALESCE(?, doc_id),
                    chunks_count = ?,
                    dept_id = ?,
                    ingest_error = ?,
                    ingested_at = ?
                WHERE product_code = ?
                """,
                (status, doc_id, chunks_count, dept_id, error_message, now, product_code),
            )
            conn.commit()

    def build_summary(self) -> InsuranceCompanyManifestSummary:
        with self._lock, self._connect() as conn:
            meta = conn.execute("SELECT * FROM company_meta WHERE uid = ?", (self.uid,)).fetchone()
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_products,
                    SUM(CASE WHEN download_status = 'downloaded' THEN 1 ELSE 0 END) AS downloaded_count,
                    SUM(CASE WHEN download_status = 'no_clause' THEN 1 ELSE 0 END) AS no_clause_count,
                    SUM(CASE WHEN download_status = 'failed' THEN 1 ELSE 0 END) AS download_failed_count,
                    SUM(CASE WHEN ingest_status = 'ingested' THEN 1 ELSE 0 END) AS ingested_count,
                    SUM(CASE WHEN ingest_status = 'failed' THEN 1 ELSE 0 END) AS ingest_failed_count,
                    COALESCE(SUM(CASE WHEN ingest_status = 'ingested' THEN chunks_count ELSE 0 END), 0) AS total_chunks
                FROM clauses
                """
            ).fetchone()

        summary = InsuranceCompanyManifestSummary(
            uid=self.uid,
            company_name=str(meta["company_name"]) if meta else "",
            company_type=str(meta["company_type"]) if meta else "",
            total_pages=int(meta["total_pages"]) if meta else 0,
            total_products=int(agg["total_products"] or 0),
            downloaded_count=int(agg["downloaded_count"] or 0),
            no_clause_count=int(agg["no_clause_count"] or 0),
            download_failed_count=int(agg["download_failed_count"] or 0),
            ingested_count=int(agg["ingested_count"] or 0),
            ingest_failed_count=int(agg["ingest_failed_count"] or 0),
            total_chunks=int(agg["total_chunks"] or 0),
            updated_at=str(meta["updated_at"]) if meta else _utcnow_iso(),
        )
        return summary

    def write_summary_json(self) -> InsuranceCompanyManifestSummary:
        summary = self.build_summary()
        self.summary_path.write_text(
            summary.model_dump_json(indent=2),
            encoding="utf-8",
        )
        return summary


class _JobRecord:
    def __init__(self, status: InsuranceSyncJobStatus) -> None:
        self.status = status
        self.cancel_event = threading.Event()
        self.lock = threading.Lock()


class InsuranceSyncManager:
    """Manages background insurance clause download and RAG ingestion jobs."""

    def __init__(
        self,
        settings: Settings,
        rag_engine: RagEngine,
        crawler: InsuranceBureauCrawler | None = None,
    ) -> None:
        self.settings = settings
        self.rag_engine = rag_engine
        self.base_dir = Path(settings.insurance_data_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.crawler = (
            crawler
            if crawler is not None
            else InsuranceBureauCrawler(
                timeout_seconds=settings.insurance_request_timeout_seconds
            )
        )
        self._jobs_lock = threading.Lock()
        self._jobs: dict[str, _JobRecord] = {}
        self._manifests: dict[str, InsuranceManifestStore] = {}

    def get_manifest(self, uid: str) -> InsuranceManifestStore:
        with self._jobs_lock:
            store = self._manifests.get(uid)
            if store is None:
                store = InsuranceManifestStore(self.base_dir, uid)
                self._manifests[uid] = store
            return store

    def list_companies(self, force_refresh: bool = False) -> list[InsuranceCompanyItem]:
        return self.crawler.fetch_company_directory(force_refresh=force_refresh)

    def get_company_status(self, uid: str) -> InsuranceCompanyManifestSummary:
        manifest_path = self.base_dir / uid / "manifest.db"
        if not manifest_path.is_file():
            return InsuranceCompanyManifestSummary(uid=uid)
        return self.get_manifest(uid).build_summary()

    def start_job(self, request: InsuranceSyncRequest) -> InsuranceSyncJobStatus:
        job_id = str(uuid.uuid4())
        now = _utcnow_iso()
        status = InsuranceSyncJobStatus(
            job_id=job_id,
            uid=request.uid,
            company_type="" if request.company_type == "auto" else request.company_type,
            dept_id=request.dept_id,
            mode=request.mode,
            status="queued",
            phase="init",
            started_at=now,
            updated_at=now,
        )
        record = _JobRecord(status)
        with self._jobs_lock:
            self._jobs[job_id] = record

        thread = threading.Thread(
            target=self._run_job,
            args=(record, request),
            name=f"ins-sync-{request.uid}-{job_id[:8]}",
            daemon=True,
        )
        thread.start()
        return status.model_copy(deep=True)

    def run_job_sync(self, request: InsuranceSyncRequest, on_progress=None) -> InsuranceSyncJobStatus:
        """Execute a sync job synchronously (used by CLI)."""
        job_id = str(uuid.uuid4())
        now = _utcnow_iso()
        status = InsuranceSyncJobStatus(
            job_id=job_id,
            uid=request.uid,
            company_type="" if request.company_type == "auto" else request.company_type,
            dept_id=request.dept_id,
            mode=request.mode,
            status="queued",
            phase="init",
            started_at=now,
            updated_at=now,
        )
        record = _JobRecord(status)
        with self._jobs_lock:
            self._jobs[job_id] = record
        self._run_job(record, request, on_progress=on_progress)
        return record.status.model_copy(deep=True)

    def list_jobs(self) -> list[InsuranceSyncJobStatus]:
        with self._jobs_lock:
            records = list(self._jobs.values())
        items = [r.status.model_copy(deep=True) for r in records]
        items.sort(key=lambda s: s.started_at, reverse=True)
        return items

    def get_job(self, job_id: str) -> InsuranceSyncJobStatus | None:
        with self._jobs_lock:
            record = self._jobs.get(job_id)
        if record is None:
            return None
        with record.lock:
            return record.status.model_copy(deep=True)

    def cancel_job(self, job_id: str) -> InsuranceSyncJobStatus | None:
        with self._jobs_lock:
            record = self._jobs.get(job_id)
        if record is None:
            return None
        record.cancel_event.set()
        with record.lock:
            if record.status.status in {"queued", "running"}:
                record.status.current_item = "正在取消任務..."
                record.status.updated_at = _utcnow_iso()
            return record.status.model_copy(deep=True)

    def _update_status(
        self,
        record: _JobRecord,
        on_progress=None,
        **kwargs: Any,
    ) -> None:
        error_to_add = kwargs.pop("append_error", None)
        with record.lock:
            for key, value in kwargs.items():
                setattr(record.status, key, value)
            if error_to_add:
                record.status.recent_errors.append(str(error_to_add)[:300])
                if len(record.status.recent_errors) > _MAX_RECENT_ERRORS:
                    record.status.recent_errors = record.status.recent_errors[-_MAX_RECENT_ERRORS:]
            record.status.updated_at = _utcnow_iso()
            snapshot = record.status.model_copy(deep=True) if on_progress is not None else None
        if on_progress is not None and snapshot is not None:
            on_progress(snapshot)

    def _run_job(self, record: _JobRecord, request: InsuranceSyncRequest, on_progress=None) -> None:
        manifest = self.get_manifest(request.uid)
        self._update_status(record, on_progress, status="running", phase="init")

        try:
            company_meta = manifest.get_company_meta()
            company_name = company_meta.get("company_name") or ""
            resolved_type = company_meta.get("company_type") or ""
            scoped_codes: set[str] | None = None

            if request.mode in {"download_and_ingest", "download_only"}:
                company_name, resolved_type = self.crawler.resolve_company(
                    request.uid, request.company_type
                )
                manifest.upsert_company_meta(company_name, resolved_type)
                self._update_status(
                    record,
                    on_progress,
                    phase="listing",
                    company_name=company_name,
                    company_type=resolved_type,
                    current_item=f"正在掃描 {company_name} 商品列表...",
                )

                def _on_page(page_no: int, total_pages: int, rows: list[DiscoveredProduct]) -> None:
                    manifest.upsert_products(rows)
                    self._update_status(
                        record,
                        on_progress,
                        scanned_pages=page_no,
                        total_pages=total_pages,
                        total_products=record.status.total_products + len(rows),
                        current_item=f"已掃描第 {page_no}/{total_pages} 頁",
                    )

                products, total_pages = self.crawler.list_company_products(
                    request.uid,
                    resolved_type,  # type: ignore[arg-type]
                    max_pages=request.max_pages,
                    max_products=request.max_products,
                    on_page=_on_page,
                    cancel_event=record.cancel_event,
                )
                manifest.upsert_company_meta(
                    company_name,
                    resolved_type,
                    total_pages=total_pages,
                    total_products=manifest.count_all_products(),
                )
                manifest.write_summary_json()

                if record.cancel_event.is_set():
                    self._update_status(
                        record, on_progress, status="cancelled", phase="done", finished_at=_utcnow_iso()
                    )
                    return

                if request.max_pages is not None or request.max_products is not None:
                    scoped_codes = {p.product_code for p in products}

                # Phase 2: Downloading
                self._update_status(
                    record,
                    on_progress,
                    phase="downloading",
                    total_products=len(products),
                    current_item="正在檢查已下載條款與準備下載佇列...",
                )

                to_download = manifest.get_rows_for_download(
                    force_redownload=request.force_redownload,
                    product_codes=scoped_codes,
                )
                already_dl = max(0, len(products) - len(to_download))
                self._update_status(
                    record,
                    on_progress,
                    already_downloaded_count=already_dl,
                )

                if to_download:
                    dl_count = 0
                    no_clause_count = 0
                    dl_fail_count = 0

                    def _download_one(row: dict[str, Any]):
                        if record.cancel_event.is_set():
                            return row, None
                        actions = tuple(json.loads(row.get("available_actions") or "[]"))
                        result = self.crawler.download_product_clause(
                            request.uid,
                            resolved_type,  # type: ignore[arg-type]
                            row["product_code"],
                            row["product_name"],
                            manifest.files_dir,
                            available_actions=actions,
                        )
                        return row, result

                    with ThreadPoolExecutor(max_workers=request.concurrency) as pool:
                        futures = [pool.submit(_download_one, r) for r in to_download]
                        for fut in as_completed(futures):
                            row, res = fut.result()
                            if res is None:
                                continue
                            code = row["product_code"]
                            name = row["product_name"]
                            if res.status == "downloaded" and res.files:
                                primary = {
                                    "file_path": str(res.files[0].file_path),
                                    "filename": res.files[0].filename,
                                    "file_ext": res.files[0].file_ext,
                                    "file_size": res.files[0].file_size,
                                    "file_sha256": res.files[0].file_sha256,
                                }
                                extras = [
                                    {
                                        "file_path": str(f.file_path),
                                        "filename": f.filename,
                                        "file_ext": f.file_ext,
                                        "file_size": f.file_size,
                                        "file_sha256": f.file_sha256,
                                    }
                                    for f in res.files[1:]
                                ]
                                manifest.record_download_result(
                                    code,
                                    status="downloaded",
                                    source_url=res.source_url,
                                    primary_file=primary,
                                    extra_files=extras,
                                    error_message=res.error_message,
                                )
                                dl_count += 1
                                self._update_status(
                                    record,
                                    on_progress,
                                    downloaded_count=dl_count,
                                    current_item=f"已下載：{code} {name}",
                                )
                            elif res.status == "no_clause":
                                manifest.record_download_result(
                                    code,
                                    status="no_clause",
                                    source_url=res.source_url,
                                )
                                no_clause_count += 1
                                self._update_status(
                                    record,
                                    on_progress,
                                    no_clause_count=no_clause_count,
                                    current_item=f"無條款附件：{code} {name}",
                                )
                            else:
                                manifest.record_download_result(
                                    code,
                                    status="failed",
                                    source_url=res.source_url,
                                    error_message=res.error_message,
                                )
                                dl_fail_count += 1
                                self._update_status(
                                    record,
                                    on_progress,
                                    download_failed_count=dl_fail_count,
                                    current_item=f"下載失敗：{code}",
                                    append_error=f"[DL {code}] {res.error_message}",
                                )

                manifest.write_summary_json()
                if record.cancel_event.is_set():
                    self._update_status(
                        record, on_progress, status="cancelled", phase="done", finished_at=_utcnow_iso()
                    )
                    return

            # Phase 3: Ingestion into Qdrant
            if request.mode in {"download_and_ingest", "ingest_only"}:
                if not company_name:
                    company_name = request.uid
                if not resolved_type:
                    resolved_type = "property" if request.company_type == "auto" else request.company_type

                self._update_status(
                    record,
                    on_progress,
                    phase="ingesting",
                    company_name=company_name,
                    company_type=resolved_type,
                    current_item="正在準備寫入 Qdrant 向量庫...",
                )

                to_ingest, skipped_ingest = manifest.get_rows_for_ingest(
                    dept_id=request.dept_id,
                    force_reingest=request.force_reingest,
                    product_codes=scoped_codes,
                )
                self._update_status(
                    record,
                    on_progress,
                    skipped_ingest_count=skipped_ingest,
                    total_products=(
                        record.status.total_products
                        if record.status.total_products > 0
                        else manifest.count_all_products()
                    ),
                )

                if to_ingest:
                    ing_count = 0
                    ing_fail_count = 0
                    total_chunks = 0
                    ingest_lock = threading.Lock()
                    # Serialize ingestion to avoid PDFium C-library thread-safety issues
                    # and keep Ollama embedding batches predictable.
                    ingest_workers = 1

                    def _ingest_one(row: dict[str, Any]) -> tuple[str, str, bool, int, str | None, str | None]:
                        if record.cancel_event.is_set():
                            return row["product_code"], row["product_name"], False, 0, None, "cancelled"
                        code = row["product_code"]
                        name = row["product_name"]
                        primary_path = Path(row["file_path"])
                        primary_doc_id = deterministic_clause_doc_id(request.uid, code, 0)
                        extra_files = json.loads(row.get("extra_files_json") or "[]")

                        try:
                            file_chunks = 0
                            base_meta = {
                                "company_uid": request.uid,
                                "company_name": company_name,
                                "company_type": resolved_type,
                                "product_code": code,
                                "product_name": name,
                                "source_url": row.get("source_url") or "",
                            }
                            resp = self.rag_engine.ingest_file(
                                primary_path.name,
                                b"",
                                request.dept_id,
                                doc_id=primary_doc_id,
                                extra_metadata={
                                    **base_meta,
                                    "file_sha256": row.get("file_sha256") or "",
                                },
                                parser_mode=request.parser_mode,
                                replace_existing=True,
                                save_upload_copy=False,
                                source_file_path=primary_path,
                            )
                            file_chunks += resp.chunks_count

                            for idx, extra in enumerate(extra_files, start=1):
                                ext = (extra.get("file_ext") or "").lower()
                                ep = Path(extra.get("file_path") or "")
                                if ext not in SUPPORTED_EXTENSIONS or not ep.is_file():
                                    continue
                                extra_doc_id = deterministic_clause_doc_id(request.uid, code, idx)
                                e_resp = self.rag_engine.ingest_file(
                                    ep.name,
                                    b"",
                                    request.dept_id,
                                    doc_id=extra_doc_id,
                                    extra_metadata={
                                        **base_meta,
                                        "file_sha256": extra.get("file_sha256") or "",
                                    },
                                    parser_mode=request.parser_mode,
                                    replace_existing=True,
                                    save_upload_copy=False,
                                    source_file_path=ep,
                                )
                                file_chunks += e_resp.chunks_count

                            return code, name, True, file_chunks, primary_doc_id, None
                        except Exception as exc:
                            return code, name, False, 0, None, str(exc)

                    with ThreadPoolExecutor(max_workers=ingest_workers) as pool:
                        futures = [pool.submit(_ingest_one, r) for r in to_ingest]
                        for fut in as_completed(futures):
                            code, name, ok, chunks, doc_id, err = fut.result()
                            if err == "cancelled":
                                continue
                            if ok:
                                manifest.record_ingest_result(
                                    code,
                                    status="ingested",
                                    doc_id=doc_id,
                                    chunks_count=chunks,
                                    dept_id=request.dept_id,
                                )
                                with ingest_lock:
                                    ing_count += 1
                                    total_chunks += chunks
                                self._update_status(
                                    record,
                                    on_progress,
                                    ingested_count=ing_count,
                                    total_chunks=total_chunks,
                                    current_item=f"已匯入 RAG：{code} {name} ({chunks} chunks)",
                                )
                            else:
                                manifest.record_ingest_result(
                                    code,
                                    status="failed",
                                    dept_id=request.dept_id,
                                    error_message=err,
                                )
                                with ingest_lock:
                                    ing_fail_count += 1
                                self._update_status(
                                    record,
                                    on_progress,
                                    ingest_failed_count=ing_fail_count,
                                    current_item=f"匯入失敗：{code}",
                                    append_error=f"[INGEST {code}] {err}",
                                )

                manifest.write_summary_json()

            final_status = "cancelled" if record.cancel_event.is_set() else "completed"
            self._update_status(
                record,
                on_progress,
                status=final_status,
                phase="done",
                current_item="已完成" if final_status == "completed" else "已取消",
                finished_at=_utcnow_iso(),
            )
        except Exception as exc:
            logger.exception("Insurance sync job %s failed for UID=%s", record.status.job_id, request.uid)
            self._update_status(
                record,
                on_progress,
                status="failed",
                phase="error",
                error_message=str(exc),
                current_item="任務發生錯誤",
                finished_at=_utcnow_iso(),
                append_error=str(exc),
            )
