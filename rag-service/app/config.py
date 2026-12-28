"""Application configuration loaded from environment variables."""

import re
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MARKDOWN_LINK_RE = re.compile(r"^\[(?P<label>[^\]]+)\]\((?P<url>https?://[^)\s]+)\)$")


def _strip_markdown_link(value: str) -> str:
    cleaned = value.strip()
    match = _MARKDOWN_LINK_RE.match(cleaned)
    if match:
        return match.group("url").strip()
    return cleaned


class Settings(BaseSettings):
    """Runtime settings for rag-service."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Qdrant
    qdrant_url: str = "http://qdrant:6333"
    qdrant_collection: str = "enterprise_docs"

    # OpenAI-Compatible LLM
    llm_base_url: str = "http://host.docker.internal:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "gemma3:12b"
    llm_context_window: int = 32768
    llm_timeout_seconds: float = 120.0

    # OpenAI-Compatible Embedding
    embed_base_url: str = "http://host.docker.internal:11434/v1"
    embed_api_key: str = "ollama"
    embed_model: str = "nomic-embed-text"
    embed_timeout_seconds: float = 120.0

    # Storage & Parsing
    upload_dir: str = "/app/uploads"
    insurance_data_dir: str = "/app/insurance_clauses"
    docling_do_ocr: bool = False
    chunk_size: int = 512
    chunk_overlap: int = 64
    embed_batch_size: int = 32
    insurance_default_concurrency: int = 6
    insurance_request_timeout_seconds: float = 30.0

    @field_validator("qdrant_url", "llm_base_url", "embed_base_url", mode="before")
    @classmethod
    def normalize_urls(cls, value: object) -> str:
        if not isinstance(value, str):
            return str(value)
        return _strip_markdown_link(value)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton settings instance."""
    return Settings()
