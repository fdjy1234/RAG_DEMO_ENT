"""Document parsing wrapper using IBM Docling (MIT) with fast pypdfium2 and plain-text support."""

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".txt", ".md"})
_AUTO_DOCLING_MIN_CHARS = 20
_PDFIUM_LOCK = threading.Lock()


class UnsupportedFileTypeError(ValueError):
    """Raised when an uploaded file extension is not supported."""


class EmptyDocumentError(ValueError):
    """Raised when a parsed document contains no extractable text."""


@dataclass(frozen=True)
class ParsedPage:
    """Normalized Markdown segment extracted from a document."""

    text: str
    page_number: int | None = None


def _decode_text_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_pdf_fast(path: Path) -> list[ParsedPage]:
    """Extract per-page text from a PDF rapidly using pypdfium2 (Apache 2.0 / BSD).

    Serialized with a module lock because PDFium's C library is not thread-safe.
    """
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        pages: list[ParsedPage] = []
        pdf = pdfium.PdfDocument(str(path))
        try:
            page_count = len(pdf)
            for index in range(page_count):
                page = pdf[index]
                textpage = None
                try:
                    textpage = page.get_textpage()
                    raw_text = textpage.get_text_range() or ""
                    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
                    if normalized:
                        pages.append(ParsedPage(text=normalized, page_number=index + 1))
                finally:
                    if textpage is not None:
                        textpage.close()
                    page.close()
        finally:
            pdf.close()

        return pages


class DocumentParser:
    """Parses PDF, DOCX, TXT, and MD files into structured Markdown pages."""

    def __init__(self, do_ocr: bool = False) -> None:
        self.do_ocr = do_ocr
        self._converter: Any | None = None

    def _get_converter(self) -> Any:
        if self._converter is None:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import (
                PdfPipelineOptions,
                TesseractCliOcrOptions,
            )
            from docling.document_converter import DocumentConverter, PdfFormatOption

            pipeline_kwargs: dict[str, Any] = {
                "do_ocr": self.do_ocr,
                "do_table_structure": True,
            }
            if self.do_ocr:
                pipeline_kwargs["ocr_options"] = TesseractCliOcrOptions(
                    lang=["eng", "chi_tra"]
                )

            pdf_options = PdfPipelineOptions(**pipeline_kwargs)
            self._converter = DocumentConverter(
                allowed_formats=[InputFormat.PDF, InputFormat.DOCX],
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options),
                },
            )
        return self._converter

    def _parse_with_docling(self, path: Path) -> list[ParsedPage]:
        converter = self._get_converter()
        result = converter.convert(str(path))
        doc = result.document

        pages: list[ParsedPage] = []
        doc_pages = getattr(doc, "pages", None) or {}
        if doc_pages:
            for page_no in sorted(doc_pages.keys()):
                md = doc.export_to_markdown(page_no=page_no).strip()
                if md:
                    pages.append(ParsedPage(text=md, page_number=int(page_no)))
        else:
            md = doc.export_to_markdown().strip()
            if md:
                pages.append(ParsedPage(text=md, page_number=None))

        return pages

    def parse_file(self, file_path: Path | str, parser_mode: str = "docling") -> list[ParsedPage]:
        """Parse a document file into one or more non-empty Markdown pages.

        parser_mode:
          - "docling": Always use IBM Docling for PDF/DOCX (default, backwards compatible).
          - "fast": Use pypdfium2 for PDF (fast text extraction).
          - "auto": Try pypdfium2 for PDF; fall back to Docling if extracted text is < 20 non-whitespace chars.
        """
        path = Path(file_path)
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise UnsupportedFileTypeError(
                f"不支援的檔案格式: {ext or '(無副檔名)'}。僅支援 .pdf, .docx, .txt, .md。"
            )

        if ext in {".txt", ".md"}:
            text = _decode_text_bytes(path.read_bytes()).strip()
            if not text:
                raise EmptyDocumentError("文件內容為空白，無法建立向量索引。")
            return [ParsedPage(text=text, page_number=None)]

        mode = (parser_mode or "docling").strip().lower()
        if ext == ".pdf" and mode in {"fast", "auto"}:
            fast_pages = _parse_pdf_fast(path)
            non_ws_chars = sum(len("".join(page.text.split())) for page in fast_pages)
            if fast_pages and (mode == "fast" or non_ws_chars >= _AUTO_DOCLING_MIN_CHARS):
                return fast_pages
            if mode == "fast":
                raise EmptyDocumentError("PDF 經快速文字擷取後無有效文字內容。")

        pages = self._parse_with_docling(path)
        if not pages:
            raise EmptyDocumentError("文件解析後無有效文字內容。")
        return pages
