"""HTTP crawler for Taiwan Insurance Bureau Disclosure Site (ins-info.ib.gov.tw)."""

from __future__ import annotations

import hashlib
import html as html_lib
import logging
import os
import re
import ssl
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import quote, urljoin

import httpx
from lxml import html as lxml_html

from app.models.schemas import InsuranceCompanyItem

logger = logging.getLogger(__name__)

BASE_URL = "https://ins-info.ib.gov.tw/customer/"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_WINDOW_OPEN_RE = re.compile(
    r"""window\.open\s*\(\s*['"]([^'"]*DownLoad\.aspx[^'"]*)['"]""",
    re.IGNORECASE,
)
_TOTAL_PAGES_RE = re.compile(r"共\s*(\d+)\s*頁")
_PAGE_PARAM_RE = re.compile(r"[?&]Page=(\d+)", re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MULTI_SPACE_RE = re.compile(r"\s+")
_MULTI_UNDER_RE = re.compile(r"_+")
_KNOWN_EXTS = (".pdf", ".docx", ".doc", ".md", ".txt", ".zip", ".rtf")
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class CrawlerError(RuntimeError):
    """Raised when scraping or downloading from ins-info.ib.gov.tw fails."""


@dataclass(frozen=True)
class DiscoveredProduct:
    """Product row discovered from Property_Layout.aspx or Life_Layout.aspx."""

    product_code: str
    product_name: str
    available_actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class DownloadedFile:
    """A single clause file saved to disk."""

    file_path: Path
    filename: str
    file_ext: str
    file_size: int
    file_sha256: str


@dataclass(frozen=True)
class ClauseDownloadResult:
    """Outcome of downloading policy clause(s) for a single product."""

    status: Literal["downloaded", "no_clause", "failed"]
    source_url: str
    files: tuple[DownloadedFile, ...] = field(default_factory=tuple)
    error_message: str | None = None


def build_ins_info_ssl_context() -> ssl.SSLContext:
    """Build SSL context compatible with ins-info.ib.gov.tw certificate chain.

    OpenSSL 3.5+ enables VERIFY_X509_STRICT by default, which rejects the
    Insurance Bureau's certificate for missing Subject Key Identifier.
    We keep full CA signature and hostname verification enabled and only clear
    VERIFY_X509_STRICT.
    """
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


def extract_hidden_fields(html_text: str) -> dict[str, str]:
    """Extract all ASP.NET hidden input fields using lxml."""
    if not html_text or not html_text.strip():
        return {}
    tree = lxml_html.fromstring(html_text)
    fields: dict[str, str] = {}
    for inp in tree.xpath('//input[translate(@type,"HIDDEN","hidden")="hidden"]'):
        name = inp.get("name")
        if name:
            fields[name] = inp.get("value") or ""
    return fields


def extract_download_url(html_text: str, base_url: str = BASE_URL) -> str | None:
    """Extract DownLoad.aspx URL from an ASP.NET postback window.open(...) script."""
    match = _WINDOW_OPEN_RE.search(html_text or "")
    if not match:
        return None
    raw_url = html_lib.unescape(match.group(1).strip())
    return urljoin(base_url, raw_url)


def detect_file_extension(data: bytes, content_type: str = "", hint_name: str = "") -> str | None:
    """Detect real document format from magic bytes; return None for HTML/invalid blobs."""
    if not data or len(data) < 64:
        return None
    head = data[:16]
    head_l = head.lstrip().lower()

    if head.startswith(b"%PDF-") or b"%PDF-" in data[:1024]:
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        low_hint = (hint_name or "").lower()
        if low_hint.endswith(".docx") or b"word/" in data[:4096]:
            return ".docx"
        if low_hint.endswith(".zip"):
            return ".zip"
        return ".docx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return ".doc"
    if head_l.startswith((b"<!doctype", b"<html", b"<script", b"<?xml")):
        return None
    if "text/html" in (content_type or "").lower():
        return None
    if "application/pdf" in (content_type or "").lower():
        return ".pdf"
    return None


def sanitize_filename(product_code: str, raw_name: str, ext: str, max_stem_len: int = 90) -> str:
    """Build a safe, readable UTF-8 filename for Windows and Linux."""
    safe_code = _UNSAFE_FILENAME_RE.sub("_", (product_code or "item").strip()).strip(" ._") or "item"
    stem = (raw_name or safe_code).strip()
    lower = stem.lower()
    for known in _KNOWN_EXTS:
        if lower.endswith(known):
            stem = stem[: -len(known)]
            break

    stem = _UNSAFE_FILENAME_RE.sub("_", stem)
    stem = _MULTI_SPACE_RE.sub(" ", stem)
    stem = _MULTI_UNDER_RE.sub("_", stem).strip(" ._")
    if not stem or stem.upper() in _WINDOWS_RESERVED:
        stem = safe_code
    if len(stem) > max_stem_len:
        stem = stem[:max_stem_len].rstrip(" ._")

    normalized_ext = ext if ext.startswith(".") else f".{ext}"
    if stem == safe_code:
        return f"{safe_code}{normalized_ext}"
    return f"{safe_code}_{stem}{normalized_ext}"


def parse_company_options(html_text: str, company_type: Literal["property", "life"]) -> list[InsuranceCompanyItem]:
    """Parse company dropdown options from announceinfo.aspx."""
    tree = lxml_html.fromstring(html_text)
    items: list[InsuranceCompanyItem] = []
    seen: set[str] = set()
    for opt in tree.xpath('//select[contains(@id,"ddlComapnyName")]/option'):
        uid = (opt.get("value") or "").strip()
        name = _MULTI_SPACE_RE.sub(" ", "".join(opt.itertext())).strip()
        if not uid or not name or uid in seen:
            continue
        seen.add(uid)
        items.append(InsuranceCompanyItem(uid=uid, name=name, company_type=company_type))
    return items


def parse_product_list_html(html_text: str) -> tuple[list[DiscoveredProduct], int]:
    """Parse DataGrid rows and total pages from Property_Layout.aspx or Life_Layout.aspx."""
    tree = lxml_html.fromstring(html_text)
    products: list[DiscoveredProduct] = []

    rows = tree.xpath('//table[contains(@id,"DataGridSearchResults")]//tr')
    for tr in rows:
        code_nodes = tr.xpath('.//span[contains(@id,"_lbProductCode")]')
        if not code_nodes:
            continue
        code = _MULTI_SPACE_RE.sub(" ", "".join(code_nodes[0].itertext())).strip()
        if not code:
            continue
        name_nodes = tr.xpath('.//span[contains(@id,"_Label4")]')
        name = (
            _MULTI_SPACE_RE.sub(" ", "".join(name_nodes[0].itertext())).strip()
            if name_nodes
            else code
        )
        actions: list[str] = []
        for opt in tr.xpath('.//select//option'):
            val = (opt.get("value") or "").strip()
            if val and val != "0" and val not in actions:
                actions.append(val)
        products.append(
            DiscoveredProduct(
                product_code=code,
                product_name=name,
                available_actions=tuple(actions),
            )
        )

    total_pages = 0
    page_info_nodes = tree.xpath('//*[contains(@id,"lblPageInfo")]')
    if page_info_nodes:
        page_text = "".join(page_info_nodes[0].itertext())
        match = _TOTAL_PAGES_RE.search(page_text)
        if match:
            total_pages = int(match.group(1))

    if total_pages == 0:
        last_links = tree.xpath('//a[contains(@id,"lbtnLast")]/@href')
        if last_links:
            match = _PAGE_PARAM_RE.search(last_links[0])
            if match:
                total_pages = int(match.group(1))

    if total_pages == 0 and products:
        total_pages = 1

    return products, total_pages


def extract_link_buttons(html_text: str) -> list[tuple[str, str]]:
    """Extract ASP.NET LinkButton (id, label) pairs from a clause detail page."""
    tree = lxml_html.fromstring(html_text)
    buttons: list[tuple[str, str]] = []
    for anchor in tree.xpath('//a[starts-with(@id,"ctl00_MainContent_LinkButton")]'):
        btn_id = (anchor.get("id") or "").strip()
        label = _MULTI_SPACE_RE.sub(" ", "".join(anchor.itertext())).strip()
        href = (anchor.get("href") or "").lower()
        if btn_id and label and "__dopostback" in href:
            buttons.append((btn_id, label))
    return buttons


def extract_html_clause_markdown(html_text: str) -> str:
    """Convert a clause detail HTML page (e.g. life5-1-2.aspx) to clean Markdown text."""
    tree = lxml_html.fromstring(html_text)
    content_nodes = tree.xpath('//*[contains(@id,"DataGrid") or contains(@id,"GridView") or contains(@id,"MainContent")]')
    root = content_nodes[0] if content_nodes else tree

    # Remove navigation, scripts, styles, forms controls
    for bad in root.xpath('.//script | .//style | .//input | .//select | .//button | .//noscript'):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)

    lines: list[str] = []
    for elem in root.xpath('.//h1 | .//h2 | .//h3 | .//h4 | .//tr'):
        tag = (elem.tag or "").lower()
        if tag in {"h1", "h2", "h3", "h4"}:
            heading = _MULTI_SPACE_RE.sub(" ", "".join(elem.itertext())).strip()
            if heading:
                lines.append(f"## {heading}")
        elif tag == "tr":
            if elem.xpath(".//table"):
                continue
            cells = []
            for cell in elem.xpath("./th | ./td"):
                txt = _MULTI_SPACE_RE.sub(" ", "".join(cell.itertext())).strip()
                txt = txt.replace("|", "\\|")
                cells.append(txt)
            non_empty = [c for c in cells if c]
            if not non_empty:
                continue
            if len(cells) == 1:
                lines.append(non_empty[0])
            else:
                lines.append("| " + " | ".join(cells) + " |")

    result = "\n\n".join(line for line in lines if line.strip()).strip()
    return result


def _write_bytes_atomic(target_path: Path, data: bytes) -> DownloadedFile:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_path.write_bytes(data)
    os.replace(tmp_path, target_path)
    sha = hashlib.sha256(data).hexdigest()
    return DownloadedFile(
        file_path=target_path,
        filename=target_path.name,
        file_ext=target_path.suffix.lower(),
        file_size=len(data),
        file_sha256=sha,
    )


class InsuranceBureauCrawler:
    """Thread-safe HTTP crawler for ins-info.ib.gov.tw."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        directory_ttl_seconds: float = 3600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url if base_url.endswith("/") else f"{base_url}/"
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self.directory_ttl_seconds = directory_ttl_seconds
        self._transport = transport
        self._ssl_ctx = build_ins_info_ssl_context()
        self._dir_lock = threading.Lock()
        self._dir_cache: tuple[float, list[InsuranceCompanyItem]] | None = None
        self._thread_local = threading.local()
        self._clients_lock = threading.Lock()
        self._clients: list[httpx.Client] = []

    def _new_client(self) -> httpx.Client:
        kwargs: dict[str, object] = {
            "timeout": httpx.Timeout(self.timeout_seconds, connect=15.0),
            "follow_redirects": True,
            "headers": {"User-Agent": DEFAULT_USER_AGENT},
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        else:
            kwargs["verify"] = self._ssl_ctx
        return httpx.Client(**kwargs)  # type: ignore[arg-type]

    def _get_worker_client(self) -> httpx.Client:
        client: httpx.Client | None = getattr(self._thread_local, "client", None)
        if client is None or client.is_closed:
            client = self._new_client()
            self._thread_local.client = client
            with self._clients_lock:
                self._clients.append(client)
        return client

    def close(self) -> None:
        with self._clients_lock:
            for client in self._clients:
                try:
                    client.close()
                except Exception:
                    pass
            self._clients.clear()

    def _request_with_retry(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                if method == "GET":
                    resp = client.get(url, headers=headers)
                else:
                    resp = client.post(url, data=data, headers=headers)
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise CrawlerError(f"HTTP {resp.status_code} for {url}")
                resp.raise_for_status()
                return resp
            except Exception as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(0.6 * (2 ** (attempt - 1)), 4.0))
        raise CrawlerError(f"請求失敗 ({method} {url}): {last_exc}") from last_exc

    def fetch_company_directory(self, force_refresh: bool = False) -> list[InsuranceCompanyItem]:
        """Fetch all Property and Life insurance companies from announceinfo.aspx."""
        now = time.monotonic()
        with self._dir_lock:
            if (
                not force_refresh
                and self._dir_cache is not None
                and (now - self._dir_cache[0]) < self.directory_ttl_seconds
            ):
                return list(self._dir_cache[1])

        companies: list[InsuranceCompanyItem] = []
        url = urljoin(self.base_url, "announceinfo.aspx")
        with self._new_client() as client:
            resp = self._request_with_retry(client, "GET", url)
            current_html = resp.text
            for ctype_val, label in (("2", "property"), ("1", "life")):
                hidden = extract_hidden_fields(current_html)
                form = dict(hidden)
                form["__EVENTTARGET"] = "ctl00$MainContent$ddlComapnyType"
                form["__EVENTARGUMENT"] = ""
                form["ctl00$MainContent$ddlComapnyType"] = ctype_val
                post_resp = self._request_with_retry(
                    client,
                    "POST",
                    url,
                    data=form,
                    headers={"Referer": url},
                )
                current_html = post_resp.text
                companies.extend(parse_company_options(current_html, label))  # type: ignore[arg-type]

        with self._dir_lock:
            self._dir_cache = (time.monotonic(), companies)
        return list(companies)

    def resolve_company(
        self,
        uid: str,
        company_type: Literal["auto", "property", "life"] = "auto",
    ) -> tuple[str, Literal["property", "life"]]:
        """Resolve company name and type ('property' or 'life') by UID."""
        try:
            directory = self.fetch_company_directory()
            for item in directory:
                if item.uid == uid:
                    if company_type in {"property", "life"} and item.company_type != company_type:
                        return item.name, company_type
                    return item.name, item.company_type
        except Exception as exc:
            logger.warning("Failed to fetch company directory for UID=%s: %s", uid, exc)

        if company_type in {"property", "life"}:
            return uid, company_type

        # Fallback probe: check Property_Layout then Life_Layout
        with self._new_client() as client:
            for probe_type, page in (("property", "Property_Layout.aspx"), ("life", "Life_Layout.aspx")):
                try:
                    url = urljoin(self.base_url, f"{page}?UID={quote(uid)}")
                    html_text = self._request_with_retry(client, "GET", url).text
                    _, total_pages = self._submit_initial_search(client, url, html_text)
                    if total_pages > 0:
                        return uid, probe_type  # type: ignore[return-value]
                except Exception:
                    continue
        return uid, "property"

    def _submit_initial_search(
        self,
        client: httpx.Client,
        layout_url: str,
        initial_html: str,
    ) -> tuple[list[DiscoveredProduct], int]:
        hidden = extract_hidden_fields(initial_html)
        form = dict(hidden)
        form["ctl00$MainContent$txtProductCode"] = ""
        form["ctl00$MainContent$txtKeyWord"] = ""
        form["ctl00$MainContent$btnQuery"] = "查詢"
        resp = self._request_with_retry(
            client,
            "POST",
            layout_url,
            data=form,
            headers={"Referer": layout_url},
        )
        return parse_product_list_html(resp.text)

    def _init_search_session(
        self,
        client: httpx.Client,
        layout_url: str,
    ) -> tuple[list[DiscoveredProduct], int]:
        resp = self._request_with_retry(client, "GET", layout_url)
        return self._submit_initial_search(client, layout_url, resp.text)

    def list_company_products(
        self,
        uid: str,
        company_type: Literal["property", "life"],
        *,
        max_pages: int | None = None,
        max_products: int | None = None,
        on_page: Callable[[int, int, list[DiscoveredProduct]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[DiscoveredProduct], int]:
        """Crawl all product listing pages for a company UID."""
        layout_page = "Property_Layout.aspx" if company_type == "property" else "Life_Layout.aspx"
        layout_url = urljoin(self.base_url, f"{layout_page}?UID={quote(uid)}")

        discovered: list[DiscoveredProduct] = []
        seen_codes: set[str] = set()

        with self._new_client() as client:
            first_products, total_pages = self._init_search_session(client, layout_url)
            if total_pages == 0:
                return [], 0

            target_pages = min(total_pages, max_pages) if max_pages else total_pages

            def _add_rows(page_no: int, rows: list[DiscoveredProduct]) -> None:
                added: list[DiscoveredProduct] = []
                for prod in rows:
                    if prod.product_code in seen_codes:
                        continue
                    if max_products is not None and len(discovered) >= max_products:
                        break
                    seen_codes.add(prod.product_code)
                    discovered.append(prod)
                    added.append(prod)
                if on_page is not None:
                    on_page(page_no, total_pages, added)

            _add_rows(1, first_products)

            for page_no in range(2, target_pages + 1):
                if cancel_event is not None and cancel_event.is_set():
                    break
                if max_products is not None and len(discovered) >= max_products:
                    break

                page_url = urljoin(self.base_url, f"{layout_page}?Page={page_no}&UID={quote(uid)}")
                resp = self._request_with_retry(client, "GET", page_url, headers={"Referer": layout_url})
                rows, _ = parse_product_list_html(resp.text)

                if not rows:
                    # ASP.NET session state may have expired — re-initialize and retry once
                    logger.info("Empty page %d for UID=%s; refreshing ASP.NET session", page_no, uid)
                    self._init_search_session(client, layout_url)
                    resp = self._request_with_retry(client, "GET", page_url, headers={"Referer": layout_url})
                    rows, _ = parse_product_list_html(resp.text)

                _add_rows(page_no, rows)

        return discovered, total_pages

    def _download_via_link_button(
        self,
        client: httpx.Client,
        detail_url: str,
        detail_html: str,
        btn_id: str,
        label: str,
    ) -> tuple[bytes, str]:
        """Trigger ASP.NET LinkButton postback and follow DownLoad.aspx redirect."""
        hidden = extract_hidden_fields(detail_html)
        form = dict(hidden)
        form["__EVENTTARGET"] = btn_id.replace("_", "$")
        form["__EVENTARGUMENT"] = ""

        post_resp = self._request_with_retry(
            client,
            "POST",
            detail_url,
            data=form,
            headers={"Referer": detail_url},
        )
        post_ctype = post_resp.headers.get("Content-Type", "")
        direct_ext = detect_file_extension(post_resp.content, post_ctype, label)
        if direct_ext is not None:
            return post_resp.content, direct_ext

        dl_url = extract_download_url(post_resp.text, self.base_url)
        if not dl_url:
            raise CrawlerError(f"無法從 LinkButton ({btn_id}) 取得下載連結")

        dl_resp = self._request_with_retry(
            client,
            "GET",
            dl_url,
            headers={"Referer": detail_url},
        )
        dl_ctype = dl_resp.headers.get("Content-Type", "")
        detected_ext = detect_file_extension(dl_resp.content, dl_ctype, label)
        if detected_ext is None:
            preview = dl_resp.text[:160].replace("\n", " ").replace("\r", " ")
            raise CrawlerError(f"下載內容非有效條款檔案 (Content-Type={dl_ctype}): {preview}")
        return dl_resp.content, detected_ext

    def download_product_clause(
        self,
        uid: str,
        company_type: Literal["property", "life"],
        product_code: str,
        product_name: str,
        output_dir: Path,
        *,
        available_actions: tuple[str, ...] = (),
    ) -> ClauseDownloadResult:
        """Download clause document(s) for a single product code."""
        client = self._get_worker_client()

        if company_type == "property":
            detail_url = urljoin(
                self.base_url,
                f"property5-1-2.aspx?UID={quote(uid)}&proc={quote(product_code)}",
            )
            return self._download_property_clause(
                client, detail_url, product_code, product_name, output_dir
            )

        return self._download_life_clause(
            client, uid, product_code, product_name, output_dir, available_actions
        )

    def _download_property_clause(
        self,
        client: httpx.Client,
        detail_url: str,
        product_code: str,
        product_name: str,
        output_dir: Path,
    ) -> ClauseDownloadResult:
        try:
            resp = self._request_with_retry(client, "GET", detail_url)
            detail_html = resp.text
            buttons = extract_link_buttons(detail_html)

            if not buttons:
                md_text = extract_html_clause_markdown(detail_html)
                if len(md_text) >= 100 and any(k in md_text for k in ("第一條", "保險契約", "條款", "承保範圍")):
                    fname = sanitize_filename(product_code, product_name, ".md")
                    saved = _write_bytes_atomic(output_dir / fname, md_text.encode("utf-8"))
                    return ClauseDownloadResult(
                        status="downloaded", source_url=detail_url, files=(saved,)
                    )
                return ClauseDownloadResult(status="no_clause", source_url=detail_url)

            # Prefer LinkButton1 first if present, keep deterministic order for any additional attachments
            buttons.sort(key=lambda pair: (0 if pair[0] == "ctl00_MainContent_LinkButton1" else 1, pair[0]))

            saved_files: list[DownloadedFile] = []
            errors: list[str] = []
            for idx, (btn_id, label) in enumerate(buttons):
                last_err: Exception | None = None
                for attempt in range(1, self.max_retries + 1):
                    try:
                        blob, ext = self._download_via_link_button(
                            client, detail_url, detail_html, btn_id, label
                        )
                        stem_source = label if len(label) >= 4 else product_name
                        code_tag = product_code if idx == 0 else f"{product_code}_att{idx + 1}"
                        fname = sanitize_filename(code_tag, stem_source, ext)
                        saved_files.append(_write_bytes_atomic(output_dir / fname, blob))
                        last_err = None
                        break
                    except Exception as exc:
                        last_err = exc
                        if attempt < self.max_retries:
                            time.sleep(0.5 * attempt)
                            try:
                                detail_html = self._request_with_retry(client, "GET", detail_url).text
                            except Exception:
                                pass
                if last_err is not None:
                    errors.append(f"{btn_id}: {last_err}")

            if saved_files:
                return ClauseDownloadResult(
                    status="downloaded",
                    source_url=detail_url,
                    files=tuple(saved_files),
                    error_message="; ".join(errors) if errors else None,
                )
            return ClauseDownloadResult(
                status="failed",
                source_url=detail_url,
                error_message="; ".join(errors) or "無法下載條款檔案",
            )
        except Exception as exc:
            return ClauseDownloadResult(
                status="failed",
                source_url=detail_url,
                error_message=str(exc),
            )

    def _download_life_clause(
        self,
        client: httpx.Client,
        uid: str,
        product_code: str,
        product_name: str,
        output_dir: Path,
        available_actions: tuple[str, ...],
    ) -> ClauseDownloadResult:
        info_url = urljoin(
            self.base_url,
            f"life5-1-1.aspx?UID={quote(uid)}&proc={quote(product_code)}",
        )
        clause_url = urljoin(
            self.base_url,
            f"life5-1-2.aspx?UID={quote(uid)}&proc={quote(product_code)}",
        )
        try:
            # 1) Try downloadable PDF contract clause on life5-1-1.aspx (LinkButton8)
            if not available_actions or "1" in available_actions:
                resp = self._request_with_retry(client, "GET", info_url)
                buttons = extract_link_buttons(resp.text)
                clause_btns = [
                    b for b in buttons if b[0] == "ctl00_MainContent_LinkButton8" or "條款" in b[1]
                ]
                if clause_btns:
                    btn_id, label = clause_btns[0]
                    blob, ext = self._download_via_link_button(
                        client, info_url, resp.text, btn_id, label
                    )
                    fname = sanitize_filename(product_code, label or product_name, ext)
                    saved = _write_bytes_atomic(output_dir / fname, blob)
                    return ClauseDownloadResult(
                        status="downloaded", source_url=info_url, files=(saved,)
                    )

            # 2) Fallback: HTML clause table on life5-1-2.aspx
            if not available_actions or "2" in available_actions:
                resp2 = self._request_with_retry(client, "GET", clause_url)
                md_text = extract_html_clause_markdown(resp2.text)
                if len(md_text) >= 80:
                    fname = sanitize_filename(product_code, product_name, ".md")
                    saved = _write_bytes_atomic(output_dir / fname, md_text.encode("utf-8"))
                    return ClauseDownloadResult(
                        status="downloaded", source_url=clause_url, files=(saved,)
                    )

            return ClauseDownloadResult(status="no_clause", source_url=info_url)
        except Exception as exc:
            return ClauseDownloadResult(
                status="failed",
                source_url=info_url,
                error_message=str(exc),
            )
