"""FastAPI endpoint contract tests using TestClient and in-memory Qdrant."""

from pathlib import Path
from typing import Any, List

from fastapi.testclient import TestClient
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.base.llms.types import CompletionResponse, CompletionResponseGen, LLMMetadata
from llama_index.core.llms.custom import CustomLLM
from qdrant_client import QdrantClient

from app.config import Settings
from app.main import create_app, get_rag_engine
from app.services.parser import DocumentParser
from app.services.rag_engine import RagEngine
from app.services.vector_store import VectorStoreService


class SimpleEmbed(BaseEmbedding):
    def __init__(self) -> None:
        super().__init__(model_name="api-test-embed")

    def _vec(self, text: str) -> List[float]:
        return [
            1.0 if "報帳" in text or "差旅" in text else 0.1,
            1.0 if "核保" in text or "UW" in text else 0.1,
            1.0 if "IT-SEC" in text or "資安" in text else 0.1,
        ]

    def _get_query_embedding(self, query: str) -> List[float]:
        return self._vec(query)

    def _get_text_embedding(self, text: str) -> List[float]:
        return self._vec(text)

    async def _aget_query_embedding(self, query: str) -> List[float]:
        return self._vec(query)

    async def _aget_text_embedding(self, text: str) -> List[float]:
        return self._vec(text)


class SimpleLLM(CustomLLM):
    fail_with_error: bool = False
    model_name: str = "gemma3:12b"

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(context_window=8192, num_output=256, model_name=self.model_name)

    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        if self.fail_with_error:
            raise ConnectionError("LLM server offline")
        return CompletionResponse(text="這是測試回答。")

    def stream_complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponseGen:
        yield self.complete(prompt, formatted=formatted, **kwargs)


def _create_test_client(tmp_path: Path, fail_llm: bool = False, qdrant_down: bool = False) -> TestClient:
    settings = Settings(
        _env_file=None,
        qdrant_collection="api_test_docs",
        upload_dir=str(tmp_path / "uploads"),
        llm_model="gemma3:12b",
    )
    client = QdrantClient(":memory:")
    vs = VectorStoreService(settings=settings, client=client)
    if qdrant_down:
        vs.is_connected = lambda: False  # type: ignore[method-assign]
    engine = RagEngine(
        settings=settings,
        vector_store_service=vs,
        parser=DocumentParser(do_ocr=False),
        llm=SimpleLLM(fail_with_error=fail_llm),
        embed_model=SimpleEmbed(),
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_rag_engine] = lambda: engine
    return TestClient(app)


def test_health_endpoint_ok_and_degraded(tmp_path: Path) -> None:
    ok_client = _create_test_client(tmp_path / "ok")
    resp = ok_client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "qdrant_connected": True,
        "llm_model": "gemma3:12b",
    }

    down_client = _create_test_client(tmp_path / "down", qdrant_down=True)
    resp_down = down_client.get("/health")
    assert resp_down.status_code == 200
    assert resp_down.json() == {
        "status": "degraded",
        "qdrant_connected": False,
        "llm_model": "gemma3:12b",
    }


def test_ingest_list_chat_and_delete_endpoints(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    # Ingest general doc (default dept_id)
    r_gen = client.post(
        "/api/v1/documents/ingest",
        files={"file": ("expense.md", "# 報帳規章\n\n差旅膳食每日 NT$800。".encode("utf-8"), "text/markdown")},
    )
    assert r_gen.status_code == 200
    gen_body = r_gen.json()
    assert gen_body["dept_id"] == "general"
    assert gen_body["filename"] == "expense.md"
    assert gen_body["chunks_count"] >= 1

    # Ingest underwriting doc
    r_uw = client.post(
        "/api/v1/documents/ingest",
        data={"dept_id": "underwriting"},
        files={"file": ("uw.txt", "核保機密規則 UW-SECRET".encode("utf-8"), "text/plain")},
    )
    assert r_uw.status_code == 200
    uw_body = r_uw.json()
    assert uw_body["dept_id"] == "underwriting"

    # List documents (all and filtered)
    r_all = client.get("/api/v1/documents")
    assert r_all.status_code == 200
    assert len(r_all.json()) == 2

    r_filtered = client.get("/api/v1/documents", params={"dept_id": "underwriting"})
    assert r_filtered.status_code == 200
    assert len(r_filtered.json()) == 1
    assert r_filtered.json()[0]["doc_id"] == uw_body["doc_id"]

    # Chat respects department filter
    r_chat_gen = client.post(
        "/api/v1/chat",
        json={"question": "核保 UW 規則是什麼？", "dept_id": "general", "top_k": 5},
    )
    assert r_chat_gen.status_code == 200
    citations_gen = r_chat_gen.json()["citations"]
    assert all(c["dept_id"] == "general" for c in citations_gen)

    # Delete existing then missing
    r_del = client.delete(f"/api/v1/documents/{uw_body['doc_id']}")
    assert r_del.status_code == 200
    r_del_again = client.delete(f"/api/v1/documents/{uw_body['doc_id']}")
    assert r_del_again.status_code == 404


def test_ingest_invalid_extension_and_dept_id(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    r_bad_ext = client.post(
        "/api/v1/documents/ingest",
        files={"file": ("bad.exe", b"MZ", "application/octet-stream")},
    )
    assert r_bad_ext.status_code == 400
    assert "detail" in r_bad_ext.json()

    r_bad_dept = client.post(
        "/api/v1/documents/ingest",
        data={"dept_id": "../evil"},
        files={"file": ("ok.md", "# test".encode("utf-8"), "text/markdown")},
    )
    assert r_bad_dept.status_code in (400, 422)


def test_chat_upstream_error_returns_502(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path, fail_llm=True)
    r_ing = client.post(
        "/api/v1/documents/ingest",
        files={"file": ("expense.md", "# 報帳\n\n差旅報帳說明。".encode("utf-8"), "text/markdown")},
    )
    assert r_ing.status_code == 200

    r_chat = client.post(
        "/api/v1/chat",
        json={"question": "報帳說明？", "dept_id": "general", "top_k": 5},
    )
    assert r_chat.status_code == 502
    assert "detail" in r_chat.json()
