"""Unit tests for backend settings and Pydantic DTO schemas."""

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.models.schemas import (
    ChatRequest,
    ChatResponse,
    CitationItem,
    DocumentItem,
    HealthResponse,
    IngestResponse,
    normalize_dept_id,
)


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.qdrant_url == "http://qdrant:6333"
    assert settings.qdrant_collection == "enterprise_docs"
    assert settings.llm_base_url == "http://host.docker.internal:11434/v1"
    assert settings.llm_api_key == "ollama"
    assert settings.llm_model == "gemma3:12b"
    assert settings.embed_base_url == "http://host.docker.internal:11434/v1"
    assert settings.embed_api_key == "ollama"
    assert settings.embed_model == "nomic-embed-text"
    assert settings.upload_dir == "/app/uploads"
    assert settings.docling_do_ocr is False


def test_settings_strips_markdown_link_urls() -> None:
    settings = Settings(
        _env_file=None,
        qdrant_url="[http://localhost:6333](http://localhost:6333)",
        llm_base_url="[http://localhost:11434/v1](http://localhost:11434/v1)",
        embed_base_url="[http://host.docker.internal:11434/v1](http://host.docker.internal:11434/v1)",
    )
    assert settings.qdrant_url == "http://localhost:6333"
    assert settings.llm_base_url == "http://localhost:11434/v1"
    assert settings.embed_base_url == "http://host.docker.internal:11434/v1"


def test_normalize_dept_id() -> None:
    assert normalize_dept_id("  Underwriting  ") == "underwriting"
    assert normalize_dept_id("IT_Ops-1") == "it_ops-1"
    assert normalize_dept_id("") == "general"
    assert normalize_dept_id("   ") == "general"

    with pytest.raises(ValueError):
        normalize_dept_id("../etc")
    with pytest.raises(ValueError):
        normalize_dept_id("dept with spaces")


def test_chat_request_validation() -> None:
    req = ChatRequest(question="  報帳流程有哪些規定？  ", dept_id=" IT ")
    assert req.question == "報帳流程有哪些規定？"
    assert req.dept_id == "it"
    assert req.top_k == 5

    with pytest.raises(ValidationError):
        ChatRequest(question="   ")

    with pytest.raises(ValidationError):
        ChatRequest(question="合法問題", dept_id="../secret")

    with pytest.raises(ValidationError):
        ChatRequest(question="合法問題", top_k=0)

    with pytest.raises(ValidationError):
        ChatRequest(question="合法問題", top_k=21)


def test_response_dtos_serialization() -> None:
    health = HealthResponse(status="ok", qdrant_connected=True, llm_model="gemma3:12b")
    assert health.model_dump() == {
        "status": "ok",
        "qdrant_connected": True,
        "llm_model": "gemma3:12b",
    }

    ingest = IngestResponse(
        doc_id="11111111-1111-1111-1111-111111111111",
        filename="policy.pdf",
        dept_id="general",
        chunks_count=12,
    )
    assert ingest.chunks_count == 12

    doc_item = DocumentItem(
        doc_id="11111111-1111-1111-1111-111111111111",
        filename="policy.pdf",
        dept_id="general",
        uploaded_at="2026-12-28T03:00:00+00:00",
    )
    assert doc_item.dept_id == "general"

    cit_with_page = CitationItem(
        doc_id="11111111-1111-1111-1111-111111111111",
        filename="expense_policy.pdf",
        dept_id="general",
        page_number=3,
        score=0.87,
        snippet="摘錄的原文片段...",
    )
    cit_without_page = CitationItem(
        doc_id="22222222-2222-2222-2222-222222222222",
        filename="notes.md",
        dept_id="it",
        page_number=None,
        score=0.75,
        snippet="無頁碼片段",
    )
    chat_resp = ChatResponse(
        answer="根據規章內容...",
        citations=[cit_with_page, cit_without_page],
    )
    dumped = chat_resp.model_dump()
    assert dumped["citations"][0]["page_number"] == 3
    assert dumped["citations"][1]["page_number"] is None
