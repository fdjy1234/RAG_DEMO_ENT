"""Qdrant client wrapper and collection/payload management."""

import logging

from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import QdrantClient
from qdrant_client.http import models as rest

from app.config import Settings
from app.models.schemas import DocumentItem, normalize_dept_id

logger = logging.getLogger(__name__)

_LIST_PAYLOAD_FIELDS = [
    "doc_id",
    "filename",
    "dept_id",
    "uploaded_at",
    "company_uid",
    "company_name",
    "product_code",
    "product_name",
]


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class VectorStoreService:
    """Manages Qdrant connectivity, collection indexes, listing, and deletion."""

    def __init__(self, settings: Settings, client: QdrantClient | None = None) -> None:
        self.settings = settings
        self.collection_name = settings.qdrant_collection
        self.client = client if client is not None else QdrantClient(url=settings.qdrant_url)
        self._indexes_ensured = False

    def is_connected(self) -> bool:
        """Check whether Qdrant is reachable."""
        try:
            self.client.get_collections()
            return True
        except Exception as exc:  # pragma: no cover - defensive health probe
            logger.warning("Qdrant health check failed: %s", exc)
            return False

    def collection_exists(self) -> bool:
        """Return True if the configured collection exists in Qdrant."""
        return self.client.collection_exists(self.collection_name)

    def ensure_payload_indexes(self) -> None:
        """Create keyword payload indexes for fast metadata filtering."""
        if self._indexes_ensured or not self.collection_exists():
            return

        for field_name in ("doc_id", "dept_id", "company_uid", "product_code"):
            try:
                self.client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field_name,
                    field_schema=rest.PayloadSchemaType.KEYWORD,
                )
            except Exception as exc:
                logger.debug("Skipping payload index creation for %s: %s", field_name, exc)

        self._indexes_ensured = True

    def get_vector_store(self) -> QdrantVectorStore:
        """Return a LlamaIndex QdrantVectorStore bound to the configured collection."""
        return QdrantVectorStore(
            client=self.client,
            collection_name=self.collection_name,
            enable_hybrid=False,
        )

    def doc_exists(self, doc_id: str) -> bool:
        """Return True if at least one Qdrant point exists for doc_id."""
        if not self.collection_exists():
            return False

        doc_filter = rest.Filter(
            must=[
                rest.FieldCondition(
                    key="doc_id",
                    match=rest.MatchValue(value=doc_id),
                )
            ]
        )
        matched = self.client.count(
            collection_name=self.collection_name,
            count_filter=doc_filter,
            exact=True,
        ).count
        return int(matched) > 0

    def list_documents(
        self,
        dept_id: str | None = None,
        company_uid: str | None = None,
    ) -> list[DocumentItem]:
        """Return deduplicated documents stored in Qdrant, optionally filtered by dept_id and/or company_uid."""
        if not self.collection_exists():
            return []

        conditions: list[rest.Condition] = []
        if dept_id is not None and dept_id.strip():
            normalized_dept = normalize_dept_id(dept_id)
            conditions.append(
                rest.FieldCondition(
                    key="dept_id",
                    match=rest.MatchValue(value=normalized_dept),
                )
            )
        if company_uid is not None and company_uid.strip():
            conditions.append(
                rest.FieldCondition(
                    key="company_uid",
                    match=rest.MatchValue(value=company_uid.strip()),
                )
            )

        scroll_filter: rest.Filter | None = rest.Filter(must=conditions) if conditions else None

        docs_by_id: dict[str, DocumentItem] = {}
        offset: rest.PointId | None = None

        while True:
            points, next_offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=scroll_filter,
                limit=1000,
                offset=offset,
                with_payload=_LIST_PAYLOAD_FIELDS,
                with_vectors=False,
            )

            for point in points:
                payload = point.payload or {}
                doc_id = str(payload.get("doc_id") or "")
                if not doc_id or doc_id in docs_by_id:
                    continue
                docs_by_id[doc_id] = DocumentItem(
                    doc_id=doc_id,
                    filename=str(payload.get("filename") or ""),
                    dept_id=str(payload.get("dept_id") or "general"),
                    uploaded_at=str(payload.get("uploaded_at") or ""),
                    company_uid=_opt_str(payload.get("company_uid")),
                    company_name=_opt_str(payload.get("company_name")),
                    product_code=_opt_str(payload.get("product_code")),
                    product_name=_opt_str(payload.get("product_name")),
                )

            if next_offset is None:
                break
            offset = next_offset

        return sorted(docs_by_id.values(), key=lambda item: item.uploaded_at, reverse=True)

    def delete_document_vectors(self, doc_id: str) -> int:
        """Delete all Qdrant points belonging to doc_id and return deleted point count."""
        if not self.collection_exists():
            return 0

        doc_filter = rest.Filter(
            must=[
                rest.FieldCondition(
                    key="doc_id",
                    match=rest.MatchValue(value=doc_id),
                )
            ]
        )
        matched_count = self.client.count(
            collection_name=self.collection_name,
            count_filter=doc_filter,
            exact=True,
        ).count

        if matched_count > 0:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=rest.FilterSelector(filter=doc_filter),
                wait=True,
            )

        return int(matched_count)
