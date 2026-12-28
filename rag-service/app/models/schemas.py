"""Request and response Pydantic DTO schemas for rag-service."""

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

_DEPT_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_UID_RE = re.compile(r"^\d{8}$")


def normalize_dept_id(dept_id: str | None) -> str:
    """Validate and normalize a department identifier."""
    if dept_id is None:
        return "general"
    normalized = dept_id.strip().lower()
    if not normalized:
        return "general"
    if not _DEPT_ID_RE.match(normalized):
        raise ValueError(
            "dept_id 僅允許英數字、底線 (_) 與連字號 (-)，長度需介於 1 至 64 字元。"
        )
    return normalized


def normalize_company_uid(uid: str) -> str:
    """Validate an 8-digit Taiwan company unified business number (統編)."""
    cleaned = (uid or "").strip()
    if not _UID_RE.match(cleaned):
        raise ValueError("公司統編 (uid) 必須為 8 碼數字，例如 03458403。")
    return cleaned


class HealthResponse(BaseModel):
    status: str
    qdrant_connected: bool
    llm_model: str


class IngestResponse(BaseModel):
    doc_id: str
    filename: str
    dept_id: str
    chunks_count: int


class DocumentItem(BaseModel):
    doc_id: str
    filename: str
    dept_id: str
    uploaded_at: str
    company_uid: Optional[str] = None
    company_name: Optional[str] = None
    product_code: Optional[str] = None
    product_name: Optional[str] = None


class DeleteDocumentResponse(BaseModel):
    deleted: bool
    doc_id: str


class ChatRequest(BaseModel):
    question: str
    dept_id: str = "general"
    top_k: int = Field(default=5, ge=1, le=20)
    company_uid: Optional[str] = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question 不可為空白。")
        return cleaned

    @field_validator("dept_id", mode="before")
    @classmethod
    def validate_dept_id(cls, value: str | None) -> str:
        return normalize_dept_id(value)

    @field_validator("company_uid", mode="before")
    @classmethod
    def validate_company_uid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not re.match(r"^[a-zA-Z0-9_-]{1,32}$", cleaned):
            raise ValueError("company_uid 格式不正確。")
        return cleaned


class CitationItem(BaseModel):
    doc_id: str
    filename: str
    dept_id: str
    page_number: Optional[int] = None
    score: float
    snippet: str
    company_uid: Optional[str] = None
    company_name: Optional[str] = None
    product_code: Optional[str] = None
    product_name: Optional[str] = None


class ChatResponse(BaseModel):
    answer: str
    citations: list[CitationItem]


class InsuranceCompanyItem(BaseModel):
    uid: str
    name: str
    company_type: Literal["property", "life"]


class InsuranceSyncRequest(BaseModel):
    uid: str
    company_type: Literal["auto", "property", "life"] = "auto"
    dept_id: str = "general"
    mode: Literal["download_and_ingest", "download_only", "ingest_only"] = "download_and_ingest"
    concurrency: int = Field(default=6, ge=1, le=16)
    force_redownload: bool = False
    force_reingest: bool = False
    max_pages: Optional[int] = Field(default=None, ge=1)
    max_products: Optional[int] = Field(default=None, ge=1)
    parser_mode: Literal["auto", "fast", "docling"] = "auto"

    @field_validator("uid", mode="before")
    @classmethod
    def validate_uid(cls, value: str) -> str:
        return normalize_company_uid(value)

    @field_validator("dept_id", mode="before")
    @classmethod
    def validate_dept_id(cls, value: str | None) -> str:
        return normalize_dept_id(value)


class InsuranceSyncJobStatus(BaseModel):
    job_id: str
    uid: str
    company_name: str = ""
    company_type: str = ""
    dept_id: str = "general"
    mode: str = "download_and_ingest"
    status: Literal["queued", "running", "completed", "cancelled", "failed"] = "queued"
    phase: Literal["init", "listing", "downloading", "ingesting", "done", "error"] = "init"
    total_pages: int = 0
    scanned_pages: int = 0
    total_products: int = 0
    downloaded_count: int = 0
    already_downloaded_count: int = 0
    no_clause_count: int = 0
    download_failed_count: int = 0
    ingested_count: int = 0
    skipped_ingest_count: int = 0
    ingest_failed_count: int = 0
    total_chunks: int = 0
    current_item: str = ""
    started_at: str = ""
    updated_at: str = ""
    finished_at: Optional[str] = None
    error_message: Optional[str] = None
    recent_errors: list[str] = Field(default_factory=list)


class InsuranceCompanyManifestSummary(BaseModel):
    uid: str
    company_name: str = ""
    company_type: str = ""
    total_pages: int = 0
    total_products: int = 0
    downloaded_count: int = 0
    no_clause_count: int = 0
    download_failed_count: int = 0
    ingested_count: int = 0
    ingest_failed_count: int = 0
    total_chunks: int = 0
    updated_at: str = ""
