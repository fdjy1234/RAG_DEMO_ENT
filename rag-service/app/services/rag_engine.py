"""LlamaIndex RAG ingestion, retrieval, permission filtering, and QA synthesis."""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from llama_index.core import (
    Document,
    PromptTemplate,
    StorageContext,
    VectorStoreIndex,
    get_response_synthesizer,
)
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.llms.llm import LLM
from llama_index.core.node_parser import MarkdownNodeParser, SentenceSplitter
from llama_index.core.schema import BaseNode, NodeRelationship, RelatedNodeInfo
from llama_index.core.vector_stores.types import (
    FilterOperator,
    MetadataFilter,
    MetadataFilters,
)
from llama_index.embeddings.openai import OpenAIEmbedding
from llama_index.llms.openai_like import OpenAILike

from app.config import Settings
from app.models.schemas import (
    ChatRequest,
    ChatResponse,
    CitationItem,
    IngestResponse,
    normalize_dept_id,
)
from app.services.parser import (
    SUPPORTED_EXTENSIONS,
    DocumentParser,
    EmptyDocumentError,
    UnsupportedFileTypeError,
)
from app.services.vector_store import VectorStoreService

logger = logging.getLogger(__name__)

_MAX_SNIPPET_LENGTH = 400

ENTERPRISE_QA_PROMPT = PromptTemplate(
    "你是一位嚴謹的企業知識庫助理。請**僅根據下方提供的參考文件內容**回答使用者的問題。\n"
    "若參考文件不足以回答，請明確說明查無相關規定，切勿自行編造資訊。\n"
    "請以清晰易讀的繁體中文 Markdown 格式回覆（必要時可使用條列或表格）。\n\n"
    "參考文件內容：\n"
    "---------------------\n"
    "{context_str}\n"
    "---------------------\n\n"
    "使用者問題：{query_str}\n\n"
    "回答："
)


class RagEngine:
    """Coordinates document parsing, chunking, embedding, Qdrant storage, and QA."""

    def __init__(
        self,
        settings: Settings,
        vector_store_service: VectorStoreService,
        parser: DocumentParser | None = None,
        llm: LLM | None = None,
        embed_model: BaseEmbedding | None = None,
    ) -> None:
        self.settings = settings
        self.vector_store_service = vector_store_service
        self.upload_dir = Path(settings.upload_dir)
        self.parser = parser if parser is not None else DocumentParser(do_ocr=settings.docling_do_ocr)
        self.llm = (
            llm
            if llm is not None
            else OpenAILike(
                model=settings.llm_model,
                api_base=settings.llm_base_url,
                api_key=settings.llm_api_key,
                is_chat_model=True,
                context_window=settings.llm_context_window,
                timeout=settings.llm_timeout_seconds,
            )
        )
        # Note: llama-index-embeddings-openai requires `model_name=` (not `model=`)
        # to accept non-OpenAI model names such as Ollama's `nomic-embed-text`.
        self.embed_model = (
            embed_model
            if embed_model is not None
            else OpenAIEmbedding(
                model_name=settings.embed_model,
                api_base=settings.embed_base_url,
                api_key=settings.embed_api_key,
                timeout=settings.embed_timeout_seconds,
            )
        )
        self._markdown_parser = MarkdownNodeParser()
        self._sentence_splitter = SentenceSplitter(
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
        )

    def _sanitize_filename(self, filename: str) -> str:
        safe_name = Path(filename or "").name.strip()
        if not safe_name or safe_name in {".", ".."}:
            raise UnsupportedFileTypeError("檔名不可為空白。")
        ext = Path(safe_name).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise UnsupportedFileTypeError(
                f"不支援的檔案格式: {ext or '(無副檔名)'}。僅支援 .pdf, .docx, .txt, .md。"
            )
        return safe_name

    def ingest_file(self, filename: str, content: bytes, dept_id: str = "general") -> IngestResponse:
        """Persist raw upload, parse via Docling/text, chunk, embed, and store in Qdrant."""
        normalized_dept = normalize_dept_id(dept_id)
        safe_filename = self._sanitize_filename(filename)

        if not content:
            raise EmptyDocumentError("上傳的檔案為空檔案。")

        doc_id = str(uuid.uuid4())
        uploaded_at = datetime.now(timezone.utc).isoformat()
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        saved_path = self.upload_dir / f"{doc_id}_{safe_filename}"
        saved_path.write_bytes(content)

        vectors_written = False
        try:
            parsed_pages = self.parser.parse_file(saved_path)
            all_nodes: list[BaseNode] = []

            for page in parsed_pages:
                doc = Document(text=page.text, id_=doc_id)
                md_nodes = self._markdown_parser.get_nodes_from_documents([doc])
                chunk_nodes = (
                    self._sentence_splitter(md_nodes)
                    if md_nodes
                    else self._sentence_splitter.get_nodes_from_documents([doc])
                )

                for node in chunk_nodes:
                    if not node.get_content().strip():
                        continue
                    # Override SOURCE relationship so QdrantVectorStore writes the exact UUID
                    # into payload["doc_id"] instead of an auto-generated node ID.
                    node.relationships[NodeRelationship.SOURCE] = RelatedNodeInfo(node_id=doc_id)
                    node.metadata = {
                        "doc_id": doc_id,
                        "filename": safe_filename,
                        "dept_id": normalized_dept,
                        "page_number": page.page_number,
                        "uploaded_at": uploaded_at,
                    }
                    node.excluded_embed_metadata_keys = ["doc_id", "dept_id", "uploaded_at"]
                    node.excluded_llm_metadata_keys = ["doc_id", "uploaded_at"]
                    all_nodes.append(node)

            if not all_nodes:
                raise EmptyDocumentError("文件切分後無任何有效文字切片。")

            vector_store = self.vector_store_service.get_vector_store()
            storage_context = StorageContext.from_defaults(vector_store=vector_store)
            VectorStoreIndex(
                nodes=all_nodes,
                storage_context=storage_context,
                embed_model=self.embed_model,
            )
            vectors_written = True
            self.vector_store_service.ensure_payload_indexes()

            return IngestResponse(
                doc_id=doc_id,
                filename=safe_filename,
                dept_id=normalized_dept,
                chunks_count=len(all_nodes),
            )
        except Exception:
            if vectors_written:
                try:
                    self.vector_store_service.delete_document_vectors(doc_id)
                except Exception as cleanup_exc:  # pragma: no cover - best-effort rollback
                    logger.warning("Failed to rollback Qdrant vectors for %s: %s", doc_id, cleanup_exc)
            if saved_path.exists():
                saved_path.unlink(missing_ok=True)
            raise

    def delete_document(self, doc_id: str) -> bool:
        """Delete document vectors from Qdrant and corresponding upload file(s) from disk."""
        deleted_vectors = self.vector_store_service.delete_document_vectors(doc_id)
        deleted_files = 0

        if self.upload_dir.exists():
            prefix = f"{doc_id}_"
            for candidate in self.upload_dir.iterdir():
                if candidate.is_file() and candidate.name.startswith(prefix):
                    candidate.unlink(missing_ok=True)
                    deleted_files += 1

        return (deleted_vectors > 0) or (deleted_files > 0)

    def chat(self, request: ChatRequest) -> ChatResponse:
        """Retrieve department-authorized chunks from Qdrant and synthesize an answer."""
        if not self.vector_store_service.collection_exists():
            return ChatResponse(
                answer="知識庫目前尚未匯入任何文件，請先前往「知識庫管理」上傳文件後再試。",
                citations=[],
            )

        allowed_depts = (
            ["general"] if request.dept_id == "general" else [request.dept_id, "general"]
        )
        filters = MetadataFilters(
            filters=[
                MetadataFilter(
                    key="dept_id",
                    value=allowed_depts,
                    operator=FilterOperator.IN,
                )
            ]
        )

        vector_store = self.vector_store_service.get_vector_store()
        index = VectorStoreIndex.from_vector_store(
            vector_store=vector_store,
            embed_model=self.embed_model,
        )
        retriever = index.as_retriever(
            similarity_top_k=request.top_k,
            filters=filters,
        )
        retrieved_nodes = retriever.retrieve(request.question)

        if not retrieved_nodes:
            return ChatResponse(
                answer="在您目前的部門權限範圍內，查無與問題相關的文件內容。",
                citations=[],
            )

        synthesizer = get_response_synthesizer(
            llm=self.llm,
            text_qa_template=ENTERPRISE_QA_PROMPT,
        )
        response = synthesizer.synthesize(
            query=request.question,
            nodes=retrieved_nodes,
        )

        citations: list[CitationItem] = []
        for node_with_score in retrieved_nodes:
            node = node_with_score.node
            metadata = node.metadata or {}
            raw_text = node.get_content().strip()
            snippet = (
                raw_text[:_MAX_SNIPPET_LENGTH] + "..."
                if len(raw_text) > _MAX_SNIPPET_LENGTH
                else raw_text
            )
            page_raw = metadata.get("page_number")
            page_number = int(page_raw) if isinstance(page_raw, int) else None
            score = round(float(node_with_score.score or 0.0), 4)
            citations.append(
                CitationItem(
                    doc_id=str(metadata.get("doc_id") or node.ref_doc_id or ""),
                    filename=str(metadata.get("filename") or ""),
                    dept_id=str(metadata.get("dept_id") or "general"),
                    page_number=page_number,
                    score=score,
                    snippet=snippet,
                )
            )

        return ChatResponse(
            answer=str(response).strip(),
            citations=citations,
        )
