"""FastAPI entrypoint for the Enterprise RAG backend microservice."""

import logging

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from app.config import Settings, get_settings
from app.models.schemas import (
    ChatRequest,
    ChatResponse,
    DeleteDocumentResponse,
    DocumentItem,
    HealthResponse,
    IngestResponse,
    normalize_dept_id,
)
from app.services.parser import EmptyDocumentError, UnsupportedFileTypeError
from app.services.rag_engine import RagEngine
from app.services.vector_store import VectorStoreService

logger = logging.getLogger(__name__)


def get_rag_engine(request: Request) -> RagEngine:
    """Lazily create and cache the shared RagEngine on app.state."""
    engine: RagEngine | None = getattr(request.app.state, "rag_engine", None)
    if engine is None:
        settings: Settings = request.app.state.settings
        vector_store_service = VectorStoreService(settings=settings)
        engine = RagEngine(settings=settings, vector_store_service=vector_store_service)
        request.app.state.rag_engine = engine
    return engine


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_settings = settings if settings is not None else get_settings()

    application = FastAPI(
        title="Enterprise RAG Service",
        description="Docling + Qdrant + LlamaIndex RAG backend API with department metadata isolation.",
        version="1.0.0",
    )
    application.state.settings = resolved_settings
    application.state.rag_engine = None

    @application.get("/health", response_model=HealthResponse)
    async def health(engine: RagEngine = Depends(get_rag_engine)) -> HealthResponse:
        connected = await run_in_threadpool(engine.vector_store_service.is_connected)
        return HealthResponse(
            status="ok" if connected else "degraded",
            qdrant_connected=connected,
            llm_model=engine.settings.llm_model,
        )

    @application.post("/api/v1/documents/ingest", response_model=IngestResponse)
    async def ingest_document(
        file: UploadFile = File(...),
        dept_id: str = Form("general"),
        engine: RagEngine = Depends(get_rag_engine),
    ) -> IngestResponse:
        try:
            normalized_dept = normalize_dept_id(dept_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        content = await file.read()
        try:
            return await run_in_threadpool(
                engine.ingest_file,
                file.filename or "",
                content,
                normalized_dept,
            )
        except (UnsupportedFileTypeError, EmptyDocumentError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Document ingestion failed for %s", file.filename)
            raise HTTPException(
                status_code=502,
                detail=f"文件匯入或向量化失敗：{exc}",
            ) from exc

    @application.get("/api/v1/documents", response_model=list[DocumentItem])
    async def list_documents(
        dept_id: str | None = Query(default=None),
        engine: RagEngine = Depends(get_rag_engine),
    ) -> list[DocumentItem]:
        try:
            return await run_in_threadpool(engine.vector_store_service.list_documents, dept_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Failed to list documents from Qdrant")
            raise HTTPException(
                status_code=502,
                detail=f"無法讀取 Qdrant 文件清單：{exc}",
            ) from exc

    @application.delete("/api/v1/documents/{doc_id}", response_model=DeleteDocumentResponse)
    async def delete_document(
        doc_id: str,
        engine: RagEngine = Depends(get_rag_engine),
    ) -> DeleteDocumentResponse:
        try:
            deleted = await run_in_threadpool(engine.delete_document, doc_id)
        except Exception as exc:
            logger.exception("Failed to delete document %s", doc_id)
            raise HTTPException(
                status_code=502,
                detail=f"刪除文件失敗：{exc}",
            ) from exc

        if not deleted:
            raise HTTPException(status_code=404, detail=f"找不到指定文件：{doc_id}")
        return DeleteDocumentResponse(deleted=True, doc_id=doc_id)

    @application.post("/api/v1/chat", response_model=ChatResponse)
    async def chat(
        payload: ChatRequest,
        engine: RagEngine = Depends(get_rag_engine),
    ) -> ChatResponse:
        try:
            return await run_in_threadpool(engine.chat, payload)
        except Exception as exc:
            logger.exception("Chat request failed for dept_id=%s", payload.dept_id)
            raise HTTPException(
                status_code=502,
                detail=f"無法連線至 LLM 或 Embedding 服務：{exc}",
            ) from exc

    return application


app = create_app()
