"""Unit tests for Docling-based DocumentParser."""

from pathlib import Path

import pytest

from app.services.parser import (
    DocumentParser,
    EmptyDocumentError,
    ParsedPage,
    UnsupportedFileTypeError,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DOCS = REPO_ROOT / "sample-docs"


def test_parse_markdown_returns_single_page_without_page_number() -> None:
    parser = DocumentParser(do_ocr=False)
    pages = parser.parse_file(SAMPLE_DOCS / "general_expense_policy.md")

    assert len(pages) == 1
    assert isinstance(pages[0], ParsedPage)
    assert pages[0].page_number is None
    assert "NT$800" in pages[0].text
    assert "15 個工作日" in pages[0].text


def test_parse_text_supports_utf8_bom_and_big5(tmp_path: Path) -> None:
    parser = DocumentParser(do_ocr=False)

    bom_file = tmp_path / "bom.txt"
    bom_file.write_bytes("員工福利說明 UTF-8 BOM".encode("utf-8-sig"))
    bom_pages = parser.parse_file(bom_file)
    assert len(bom_pages) == 1
    assert bom_pages[0].page_number is None
    assert "員工福利說明" in bom_pages[0].text
    assert not bom_pages[0].text.startswith("\ufeff")

    big5_file = tmp_path / "legacy.txt"
    big5_file.write_bytes("繁體中文 Big5 測試文件".encode("cp950"))
    big5_pages = parser.parse_file(big5_file)
    assert len(big5_pages) == 1
    assert "繁體中文 Big5 測試文件" in big5_pages[0].text


def test_parse_docx_with_docling_preserves_heading_and_table() -> None:
    parser = DocumentParser(do_ocr=False)
    pages = parser.parse_file(SAMPLE_DOCS / "underwriting_guidelines.docx")

    assert len(pages) >= 1
    combined = "\n".join(page.text for page in pages)
    assert "UW-2026-ALPHA" in combined
    assert "|" in combined
    assert "心電圖" in combined


def test_parse_pdf_with_docling_returns_two_numbered_pages_and_table() -> None:
    parser = DocumentParser(do_ocr=False)
    pages = parser.parse_file(SAMPLE_DOCS / "general_leave_policy.pdf")

    assert len(pages) == 2
    assert [p.page_number for p in pages] == [1, 2]
    assert "出勤" in pages[0].text or "請假" in pages[0].text
    assert "|" in pages[1].text
    assert "特休" in pages[1].text or "婚假" in pages[1].text


def test_parse_rejects_unsupported_extension(tmp_path: Path) -> None:
    parser = DocumentParser(do_ocr=False)
    bad = tmp_path / "malware.exe"
    bad.write_bytes(b"MZ")
    with pytest.raises(UnsupportedFileTypeError):
        parser.parse_file(bad)

    xlsx = tmp_path / "sheet.xlsx"
    xlsx.write_bytes(b"PK")
    with pytest.raises(UnsupportedFileTypeError):
        parser.parse_file(xlsx)


def test_parse_rejects_empty_file(tmp_path: Path) -> None:
    parser = DocumentParser(do_ocr=False)
    empty = tmp_path / "empty.md"
    empty.write_text("   \n\t  ", encoding="utf-8")
    with pytest.raises(EmptyDocumentError):
        parser.parse_file(empty)
