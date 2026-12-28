from functools import lru_cache
from pathlib import Path
from uuid import UUID

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://patentcompass:patentcompass_dev@127.0.0.1:15432/patentcompass"
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    db_pool_timeout: float = Field(default=30, gt=0)
    redis_url: str = "redis://127.0.0.1:16379/0"
    celery_broker_pool_limit: int = Field(default=10, ge=1)
    storage_root: Path = Path(__file__).resolve().parents[2] / "storage"
    dev_owner_id: str = "local-dev"
    default_dataset_version_id: UUID | None = None
    dispatch_interval: float = 2
    dispatch_max_inflight: int = Field(default=0, ge=0)
    dispatch_retry_seconds: int = Field(default=30, ge=1)
    lease_seconds: int = 90
    heartbeat_seconds: int = 15
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-v4.1-flash-1214"
    llm_extra_body: dict = Field(default_factory=dict)
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_batch_size: int = Field(default=10, ge=1, le=256)
    semantic_extraction_concurrency: int = Field(default=4, ge=1, le=4)
    semantic_hybrid_concurrency: int = Field(default=4, ge=1, le=4)
    semantic_taxonomy_concurrency: int = Field(default=2, ge=1, le=2)
    image_base_url: str = ""
    image_api_key: str = ""
    image_model: str = "qwen-image-3.0"
    image_timeout: float = 300
    model_timeout: float = 60

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    @property
    def embedding_enabled(self) -> bool:
        return bool(self.embedding_base_url and self.embedding_api_key and self.embedding_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
