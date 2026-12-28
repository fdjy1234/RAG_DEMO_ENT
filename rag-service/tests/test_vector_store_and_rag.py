"""Integration tests for VectorStoreService and RagEngine using in-memory Qdrant."""

from datetime import datetime
from pathlib import Path
from typing import Any, List

import pytest
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.base.llms.types import CompletionResponse, CompletionResponseGen, LLMMetadata
from llama_index.core.llms.custom import CustomLLM
from qdrant_client import QdrantClient

from app.config import Settings
from app.models.schemas import ChatRequest
from app.services.parser import DocumentParser
from app.services.rag_engine import RagEngine
from app.services.vector_store import VectorStoreService

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DOCS = REPO_ROOT / "sample-docs"

DOMAIN_TERMS = [
    ("報帳", "差旅", "膳食", "住宿", "NT$800", "副總"),
    ("請假", "特休", "病假", "婚假", "喪假", "出勤"),
    ("核保", "UW-2026-ALPHA", "保額", "三千萬", "心電圖", "財力"),
    ("資安", "IT-SEC-9901", "P1", "CISO", "PAM", "破窗", "輪替"),
]


class KeywordFakeEmbedding(BaseEmbedding):
    """Deterministic local embedding separating domain concepts without network calls."""

    def __init__(self, should_fail: bool = False) -> None:
        super().__init__(model_name="fake-keyword-embed")
        self._should_fail = should_fail

    def _embed(self, text: str) -> List[float]:
        if self._should_fail:
            raise RuntimeError("embedding upstream unavailable")
        lowered = text.lower()
        vec = [0.05] * len(DOMAIN_TERMS)
        for idx, terms in enumerate(DOMAIN_TERMS):
            hits = sum(1 for t in terms if t.lower() in lowered)
            vec[idx] += float(hits)
        norm = sum(v * v for v in vec) ** 0.5
        return [v / norm for v in vec]

    def _get_query_embedding(self, query: str) -> List[float]:
        return self._embed(query)

    def _get_text_embedding(self, text: str) -> List[float]:
        return self._embed(text)

    async def _aget_query_embedding(self, query: str) -> List[float]:
        return self._embed(query)

    async def _aget_text_embedding(self, text: str) -> List[float]:
        return self._embed(text)


class EchoContextFakeLLM(CustomLLM):
    """Returns a deterministic answer summarizing the context passed to the LLM."""

    context_window: int = 8192
    num_output: int = 512
    model_name: str = "fake-llm"

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(
            context_window=self.context_window,
            num_output=self.num_output,
            model_name=self.model_name,
        )

    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        context_section = prompt.split("使用者問題：", 1)[0]
        markers = [m for m in ("UW-2026-ALPHA", "IT-SEC-9901", "NT$800", "特休") if m in context_section]
        return CompletionResponse(text=f"根據檢索資料回答。包含標記: {', '.join(markers) or '無'}")

    def stream_complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponseGen:
        response = self.complete(prompt, formatted=formatted, **kwargs)
        yield response


def _build_engine(tmp_path: Path, should_fail_embed: bool = False) -> tuple[RagEngine, VectorStoreService, QdrantClient, Settings]:
    settings = Settings(
        _env_file=None,
        qdrant_collection="test_enterprise_docs",
        upload_dir=str(tmp_path / "uploads"),
        docling_do_ocr=False,
    )
    client = QdrantClient(":memory:")
    vector_store_service = VectorStoreService(settings=settings, client=client)
    parser = DocumentParser(do_ocr=False)
    engine = RagEngine(
        settings=settings,
        vector_store_service=vector_store_service,
        parser=parser,
        llm=EchoContextFakeLLM(),
        embed_model=KeywordFakeEmbedding(should_fail=should_fail_embed),
    )
    return engine, vector_store_service, client, settings


def test_empty_database_resilience(tmp_path: Path) -> None:
    engine, vector_store_service, _, _ = _build_engine(tmp_path)

    assert vector_store_service.is_connected() is True
    assert vector_store_service.list_documents() == []
    assert engine.delete_document("00000000-0000-0000-0000-000000000000") is False

    chat_resp = engine.chat(ChatRequest(question="報帳規定？", dept_id="general", top_k=5))
    assert chat_resp.citations == []
    assert chat_resp.answer.strip() != ""


def test_ingest_payload_department_isolation_list_and_delete(tmp_path: Path) -> None:
    engine, vector_store_service, client, settings = _build_engine(tmp_path)
    upload_dir = Path(settings.upload_dir)

    pdf_bytes = (SAMPLE_DOCS / "general_leave_policy.pdf").read_bytes()
    docx_bytes = (SAMPLE_DOCS / "underwriting_guidelines.docx").read_bytes()
    txt_bytes = (SAMPLE_DOCS / "it_security_sop.txt").read_bytes()

    pdf_res = engine.ingest_file("general_leave_policy.pdf", pdf_bytes, "general")
    uw_res = engine.ingest_file("underwriting_guidelines.docx", docx_bytes, "underwriting")
    it_res = engine.ingest_file("it_security_sop.txt", txt_bytes, "it")

    assert pdf_res.chunks_count >= 2
    assert uw_res.chunks_count >= 1
    assert it_res.chunks_count >= 1

    # Verify files saved as {doc_id}_{filename}
    assert (upload_dir / f"{pdf_res.doc_id}_general_leave_policy.pdf").is_file()
    assert (upload_dir / f"{uw_res.doc_id}_underwriting_guidelines.docx").is_file()
    assert (upload_dir / f"{it_res.doc_id}_it_security_sop.txt").is_file()

    # Verify raw Qdrant payloads contain exact required keys and top-level doc_id
    points, _ = client.scroll(
        collection_name=settings.qdrant_collection,
        limit=200,
        with_payload=True,
        with_vectors=False,
    )
    assert len(points) == pdf_res.chunks_count + uw_res.chunks_count + it_res.chunks_count

    expected_doc_ids = {pdf_res.doc_id, uw_res.doc_id, it_res.doc_id}
    pdf_pages_seen = set()
    for pt in points:
        payload = pt.payload or {}
        assert payload.get("doc_id") in expected_doc_ids
        assert "filename" in payload
        assert "dept_id" in payload
        assert "page_number" in payload
        assert "uploaded_at" in payload
        datetime.fromisoformat(payload["uploaded_at"])
        if payload["doc_id"] == pdf_res.doc_id:
            assert isinstance(payload["page_number"], int)
            pdf_pages_seen.add(payload["page_number"])
        elif payload["doc_id"] == it_res.doc_id:
            assert payload["page_number"] is None
    assert pdf_pages_seen == {1, 2}

    # Verify strict department metadata isolation
    gen_uw_query = engine.chat(ChatRequest(question="UW-2026-ALPHA 核保三千萬心電圖", dept_id="general", top_k=5))
    assert all(c.dept_id == "general" for c in gen_uw_query.citations)
    assert "UW-2026-ALPHA" not in gen_uw_query.answer

    gen_it_query = engine.chat(ChatRequest(question="IT-SEC-9901 P1 CISO PAM", dept_id="general", top_k=5))
    assert all(c.dept_id == "general" for c in gen_it_query.citations)
    assert "IT-SEC-9901" not in gen_it_query.answer

    uw_query = engine.chat(ChatRequest(question="UW-2026-ALPHA 核保三千萬心電圖", dept_id="underwriting", top_k=5))
    assert any(c.dept_id == "underwriting" for c in uw_query.citations)
    assert all(c.dept_id in {"underwriting", "general"} for c in uw_query.citations)
    assert "UW-2026-ALPHA" in uw_query.answer

    it_query = engine.chat(ChatRequest(question="IT-SEC-9901 P1 CISO PAM 破窗", dept_id="it", top_k=5))
    assert any(c.dept_id == "it" for c in it_query.citations)
    assert all(c.dept_id in {"it", "general"} for c in it_query.citations)
    assert "IT-SEC-9901" in it_query.answer

    # Verify list_documents deduplication and dept filtering
    all_docs = vector_store_service.list_documents()
    assert len(all_docs) == 3
    assert {d.doc_id for d in all_docs} == expected_doc_ids

    uw_only = vector_store_service.list_documents(dept_id="underwriting")
    assert len(uw_only) == 1
    assert uw_only[0].doc_id == uw_res.doc_id

    # Verify delete removes both vectors and disk file
    assert engine.delete_document(uw_res.doc_id) is True
    assert not (upload_dir / f"{uw_res.doc_id}_underwriting_guidelines.docx").exists()
    assert {d.doc_id for d in vector_store_service.list_documents()} == {pdf_res.doc_id, it_res.doc_id}
    assert engine.delete_document(uw_res.doc_id) is False


def test_path_traversal_sanitization_and_rollback_on_embed_error(tmp_path: Path) -> None:
    engine, _, _, settings = _build_engine(tmp_path, should_fail_embed=False)
    res = engine.ingest_file("../../evil.md", "# 安全測試內容".encode("utf-8"), "general")
    assert res.filename == "evil.md"
    saved = Path(settings.upload_dir) / f"{res.doc_id}_evil.md"
    assert saved.is_file()
    assert saved.resolve().parent == Path(settings.upload_dir).resolve()

    failing_engine, _, _, fail_settings = _build_engine(tmp_path / "fail_case", should_fail_embed=True)
    with pytest.raises(RuntimeError, match="embedding upstream unavailable"):
        failing_engine.ingest_file("rollback.md", "# 會失敗的檔案".encode("utf-8"), "general")
    fail_uploads = Path(fail_settings.upload_dir)
    assert list(fail_uploads.glob("*")) == []
