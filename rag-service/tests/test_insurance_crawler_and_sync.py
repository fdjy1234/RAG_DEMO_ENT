"""Unit and integration tests for Insurance Bureau crawler, parser fast mode, SQLite manifest, and sync API."""

from __future__ import annotations

from pathlib import Path
from typing import Any, List

import httpx
import pytest
from fastapi.testclient import TestClient
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.base.llms.types import CompletionResponse, CompletionResponseGen, LLMMetadata
from llama_index.core.llms.custom import CustomLLM
from qdrant_client import QdrantClient

from app.config import Settings
from app.main import create_app, get_insurance_sync_manager, get_rag_engine
from app.models.schemas import InsuranceSyncRequest
from app.services.insurance_crawler import (
    InsuranceBureauCrawler,
    detect_file_extension,
    extract_download_url,
    extract_hidden_fields,
    extract_html_clause_markdown,
    extract_link_buttons,
    parse_company_options,
    parse_product_list_html,
    sanitize_filename,
)
from app.services.insurance_sync import (
    InsuranceManifestStore,
    InsuranceSyncManager,
    deterministic_clause_doc_id,
)
from app.services.parser import DocumentParser, EmptyDocumentError
from app.services.rag_engine import RagEngine
from app.services.vector_store import VectorStoreService

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DOCS = REPO_ROOT / "sample-docs"

FAKE_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n" + (b"x" * 200)


class DummyEmbed(BaseEmbedding):
    def __init__(self) -> None:
        super().__init__(model_name="dummy-embed")

    def _vec(self, text: str) -> List[float]:
        return [
            1.0 if "颱風" in text or "自負額" in text else 0.1,
            1.0 if "罷工" in text or "暴動" in text else 0.1,
            0.2,
        ]

    def _get_query_embedding(self, query: str) -> List[float]:
        return self._vec(query)

    def _get_text_embedding(self, text: str) -> List[float]:
        return self._vec(text)

    async def _aget_query_embedding(self, query: str) -> List[float]:
        return self._vec(query)

    async def _aget_text_embedding(self, text: str) -> List[float]:
        return self._vec(text)


class DummyLLM(CustomLLM):
    model_name: str = "dummy-llm"

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(context_window=8192, num_output=256, model_name=self.model_name)

    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        return CompletionResponse(text="無自負額，單獨退保不予退費。")

    def stream_complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponseGen:
        yield self.complete(prompt, formatted=formatted, **kwargs)


def test_hidden_fields_download_url_and_helpers() -> None:
    html = """
    <html><body>
      <form>
        <input type="hidden" name="__VIEWSTATE" value="abc+123=" />
        <input type="hidden" name="__EVENTVALIDATION" value="xyz&amp;99" />
        <input type="text" name="ignored" value="nope" />
      </form>
      <a id="ctl00_MainContent_LinkButton1"
         href="javascript:__doPostBack('ctl00$MainContent$LinkButton1','')">保單條款(颱風).pdf</a>
      <script>
        window.open('https://ins-info.ib.gov.tw/FSC/DownLoad.aspx?file=tok123&amp;a=1');
      </script>
    </body></html>
    """
    hidden = extract_hidden_fields(html)
    assert hidden == {"__VIEWSTATE": "abc+123=", "__EVENTVALIDATION": "xyz&99"}
    assert extract_link_buttons(html) == [("ctl00_MainContent_LinkButton1", "保單條款(颱風).pdf")]
    assert extract_download_url(html) == "https://ins-info.ib.gov.tw/FSC/DownLoad.aspx?file=tok123&a=1"


def test_detect_extension_and_sanitize_filename() -> None:
    assert detect_file_extension(FAKE_PDF, "application/octet-stream", "a.pdf") == ".pdf"
    assert detect_file_extension(b"PK\x03\x04" + b"word/" + b"0" * 100, "", "doc.docx") == ".docx"
    assert detect_file_extension(b"\xd0\xcf\x11\xe0" + b"0" * 100, "", "old.doc") == ".doc"
    assert detect_file_extension(b"<!DOCTYPE html><html>err</html>" + b" " * 100, "text/html") is None
    assert detect_file_extension(b"%PDF-short") is None

    fname = sanitize_filename("113/01", '保單條款:測試*名稱?.pdf', ".pdf")
    assert fname.endswith(".pdf")
    assert "/" not in fname and ":" not in fname and "*" not in fname and "?" not in fname


def test_parse_company_options_and_product_list_html() -> None:
    dir_html = """
    <select id="ctl00_MainContent_ddlComapnyName">
      <option value=" ">請選擇</option>
      <option value="03458403">新光產物保險股份有限公司</option>
      <option value="70826461">富邦產物保險股份有限公司</option>
    </select>
    """
    companies = parse_company_options(dir_html, "property")
    assert len(companies) == 2
    assert companies[0].uid == "03458403"
    assert companies[0].company_type == "property"

    list_html = """
    <table id="ctl00_MainContent_DataGridSearchResults">
      <tr>
        <td><span id="ctl00_MainContent_DataGridSearchResults_ctl02_lbProductCode">P001</span></td>
        <td><span id="ctl00_MainContent_DataGridSearchResults_ctl02_Label4">颱風附加條款</span></td>
        <td><select id="func"><option value="0">請選擇</option><option value="1">基本</option><option value="2">條款</option></select></td>
      </tr>
      <tr>
        <td><span id="ctl00_MainContent_DataGridSearchResults_ctl03_lbProductCode">P002</span></td>
        <td><span id="ctl00_MainContent_DataGridSearchResults_ctl03_Label4">罷工附加條款</span></td>
        <td><select id="func"><option value="0">請選擇</option><option value="2">條款</option></select></td>
      </tr>
    </table>
    <a id="ctl00_MainContent_lblPageInfo">目前在第 1 頁，共 3 頁</a>
    """
    products, total_pages = parse_product_list_html(list_html)
    assert total_pages == 3
    assert len(products) == 2
    assert products[0].product_code == "P001"
    assert products[0].available_actions == ("1", "2")
    assert products[1].available_actions == ("2",)


def test_extract_html_clause_markdown() -> None:
    html = """
    <div id="ctl00_MainContent">
      <h3>保險契約條款內容</h3>
      <script>alert('bad')</script>
      <table>
        <tr><th>條次</th><th>內容</th></tr>
        <tr><td>第一條</td><td>保險範圍說明</td></tr>
      </table>
    </div>
    """
    md = extract_html_clause_markdown(html)
    assert "## 保險契約條款內容" in md
    assert "alert" not in md
    assert "| 第一條 | 保險範圍說明 |" in md


def test_fast_pdf_parser_mode() -> None:
    parser = DocumentParser(do_ocr=False)
    pages = parser.parse_file(SAMPLE_DOCS / "general_leave_policy.pdf", parser_mode="fast")
    assert len(pages) == 2
    assert [p.page_number for p in pages] == [1, 2]
    assert "出勤" in pages[0].text or "請假" in pages[0].text

    auto_pages = parser.parse_file(SAMPLE_DOCS / "general_leave_policy.pdf", parser_mode="auto")
    assert len(auto_pages) == 2


def test_crawler_sync_and_api_end_to_end_mocked(tmp_path: Path) -> None:
    real_pdf_bytes = (SAMPLE_DOCS / "general_leave_policy.pdf").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = request.url.query.decode("utf-8")
        if path.endswith("announceinfo.aspx"):
            if request.method == "GET":
                return httpx.Response(200, text='<input type="hidden" name="__VIEWSTATE" value="s0" />')
            body = request.content.decode("utf-8")
            if "ddlComapnyType=2" in body:
                return httpx.Response(
                    200,
                    text=(
                        '<input type="hidden" name="__VIEWSTATE" value="s1" />'
                        '<select id="ctl00_MainContent_ddlComapnyName">'
                        '<option value="03458403">新光產物保險股份有限公司</option>'
                        '</select>'
                    ),
                )
            return httpx.Response(
                200,
                text=(
                    '<input type="hidden" name="__VIEWSTATE" value="s2" />'
                    '<select id="ctl00_MainContent_ddlComapnyName">'
                    '<option value="03374707">國泰人壽保險股份有限公司</option>'
                    '</select>'
                ),
            )

        if path.endswith("Property_Layout.aspx"):
            if request.method == "GET" and "Page=2" not in query:
                return httpx.Response(200, text='<input type="hidden" name="__VIEWSTATE" value="p0" />')
            if request.method == "POST":
                return httpx.Response(
                    200,
                    text=(
                        '<table id="ctl00_MainContent_DataGridSearchResults">'
                        '<tr><td><span id="r_ctl02_lbProductCode">P001</span></td>'
                        '<td><span id="r_ctl02_Label4">颱風附加條款</span></td>'
                        '<td><select id="func"><option value="2">條款</option></select></td></tr>'
                        '</table>'
                        '<a id="ctl00_MainContent_lblPageInfo">目前在第 1 頁，共 2 頁</a>'
                    ),
                )
            if "Page=2" in query:
                return httpx.Response(
                    200,
                    text=(
                        '<table id="ctl00_MainContent_DataGridSearchResults">'
                        '<tr><td><span id="r_ctl02_lbProductCode">P002</span></td>'
                        '<td><span id="r_ctl02_Label4">無附件測試商品</span></td>'
                        '<td><select id="func"><option value="2">條款</option></select></td></tr>'
                        '</table>'
                        '<a id="ctl00_MainContent_lblPageInfo">目前在第 2 頁，共 2 頁</a>'
                    ),
                )

        if path.endswith("property5-1-2.aspx"):
            if "proc=P001" in query:
                if request.method == "GET":
                    return httpx.Response(
                        200,
                        text=(
                            '<input type="hidden" name="__VIEWSTATE" value="d1" />'
                            '<a id="ctl00_MainContent_LinkButton1" '
                            'href="javascript:__doPostBack(\'ctl00$MainContent$LinkButton1\',\'\')">'
                            '保單條款(颱風附加條款).pdf</a>'
                        ),
                    )
                return httpx.Response(
                    200,
                    text="<script>window.open('https://ins-info.ib.gov.tw/FSC/DownLoad.aspx?file=tok1');</script>",
                )
            return httpx.Response(200, text="<html><body><div>查無資料</div></body></html>")

        if path.endswith("DownLoad.aspx"):
            return httpx.Response(
                200,
                content=real_pdf_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )

        return httpx.Response(404, text="not found")

    transport = httpx.MockTransport(handler)
    crawler = InsuranceBureauCrawler(transport=transport, max_retries=2)

    settings = Settings(
        _env_file=None,
        qdrant_collection="ins_test_docs",
        upload_dir=str(tmp_path / "uploads"),
        insurance_data_dir=str(tmp_path / "insurance_clauses"),
        docling_do_ocr=False,
    )
    qclient = QdrantClient(":memory:")
    vs = VectorStoreService(settings=settings, client=qclient)
    engine = RagEngine(
        settings=settings,
        vector_store_service=vs,
        parser=DocumentParser(do_ocr=False),
        llm=DummyLLM(),
        embed_model=DummyEmbed(),
    )
    manager = InsuranceSyncManager(settings=settings, rag_engine=engine, crawler=crawler)

    # First run downloads and ingests P001, marks P002 as no_clause
    req = InsuranceSyncRequest(uid="03458403", concurrency=2, parser_mode="fast")
    res1 = manager.run_job_sync(req)
    assert res1.status == "completed"
    assert res1.total_pages == 2
    assert res1.total_products == 2
    assert res1.downloaded_count == 1
    assert res1.no_clause_count == 1
    assert res1.ingested_count == 1
    assert res1.total_chunks >= 2

    # Second run is idempotent — skips download & ingest
    res2 = manager.run_job_sync(req)
    assert res2.status == "completed"
    assert res2.downloaded_count == 0
    assert res2.already_downloaded_count == 1
    assert res2.ingested_count == 0
    assert res2.skipped_ingest_count == 1

    # Verify Qdrant documents contain rich insurance metadata
    docs = vs.list_documents(company_uid="03458403")
    assert len(docs) == 1
    assert docs[0].doc_id == deterministic_clause_doc_id("03458403", "P001", 0)
    assert docs[0].company_uid == "03458403"
    assert docs[0].company_name == "新光產物保險股份有限公司"
    assert docs[0].product_code == "P001"
    assert docs[0].product_name == "颱風附加條款"

    # Verify FastAPI endpoints
    app = create_app(settings=settings)
    app.dependency_overrides[get_rag_engine] = lambda: engine
    app.dependency_overrides[get_insurance_sync_manager] = lambda: manager
    api = TestClient(app)

    r_comp = api.get("/api/v1/insurance/companies")
    assert r_comp.status_code == 200
    assert len(r_comp.json()) == 2

    r_status = api.get("/api/v1/insurance/companies/03458403/status")
    assert r_status.status_code == 200
    assert r_status.json()["ingested_count"] == 1
    assert r_status.json()["no_clause_count"] == 1

    r_bad_uid = api.get("/api/v1/insurance/companies/abc/status")
    assert r_bad_uid.status_code == 400

    r_jobs = api.get("/api/v1/insurance/jobs")
    assert r_jobs.status_code == 200
    assert len(r_jobs.json()) == 2

    r_missing = api.get("/api/v1/insurance/jobs/no-such-id")
    assert r_missing.status_code == 404

    r_bad_sync = api.post("/api/v1/insurance/sync", json={"uid": "123"})
    assert r_bad_sync.status_code == 422

    # Verify manifest summary file written
    summary_path = tmp_path / "insurance_clauses" / "03458403" / "summary.json"
    assert summary_path.is_file()
    store = InsuranceManifestStore(tmp_path / "insurance_clauses", "03458403")
    assert store.build_summary().ingested_count == 1
