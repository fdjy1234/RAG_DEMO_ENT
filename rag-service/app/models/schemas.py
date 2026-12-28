"""Request and response Pydantic DTO schemas for rag-service."""

import re
from typing import Optional

from pydantic import BaseModel, Field, field_validator

_DEPT_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")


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


class DeleteDocumentResponse(BaseModel):
    deleted: bool
    doc_id: str


class ChatRequest(BaseModel):
    question: str
    dept_id: str = "general"
    top_k: int = Field(default=5, ge=1, le=20)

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


class CitationItem(BaseModel):
    doc_id: str
    filename: str
    dept_id: str
    page_number: Optional[int] = None
    score: float
    snippet: str


class ChatResponse(BaseModel):
    answer: str
    citations: list[CitationItem]
