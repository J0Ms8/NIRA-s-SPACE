from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = BACKEND_ROOT.parent


class Settings(BaseSettings):
    """Environment-driven application configuration."""

    model_config = SettingsConfigDict(
        env_file=(str(WORKSPACE_ROOT / ".env.development"), str(WORKSPACE_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Literal["development", "production", "test"] = "development"
    app_name: str = "NIRA SPACE"
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    # Model profile & local GPU budget
    dev_model_profile: Literal["dev-minimal", "dev-standard"] = "dev-minimal"
    local_gpu_max_vram_gb: float = 8.0
    local_max_concurrent_medium_models: int = 1

    # API & Security
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    jwt_secret_key: str = "dev-only-insecure-secret-replace-before-staging-64chars-minimum-0001"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_refresh_token_expire_days: int = 7
    rate_limit_default_rpm: int = 120
    rate_limit_backend: Literal["redis", "memory"] = "redis"

    # PostgreSQL + pgvector
    database_url: str = (
        "postgresql+asyncpg://nira:nira_dev_postgres@127.0.0.1:5433/nira_space"
    )

    # Redis
    redis_url: str = "redis://:nira_dev_redis@127.0.0.1:6379/0"

    # MinIO Object Storage
    minio_endpoint: str = "127.0.0.1:9000"
    minio_root_user: str = "nira_dev_minio"
    minio_root_password: str = "nira_dev_minio_secret"
    minio_bucket: str = "nira-space-dev"
    minio_secure: bool = False
    object_store_backend: Literal["minio", "local"] = "minio"
    local_storage_path: str = str(WORKSPACE_ROOT / "storage")

    # Inference Runtimes
    ollama_base_url: str = "http://127.0.0.1:11434"
    vllm_enabled: bool = False

    # Decision Engine (Laya — CPU-first, non-generative structured decisions)
    laya_enabled: bool = True
    laya_enable_in_test: bool = False
    laya_checkpoint: str = "convaiinnovations/laya-multilingual"
    laya_revision: str | None = None
    laya_device: Literal["cpu", "cuda"] = "cpu"
    laya_timeout_seconds: float = 10.0
    laya_max_input_chars: int = 4000
    laya_max_len: int = 1024
    laya_preload_on_startup: bool = False
    laya_choice_min_confidence: float = 0.65
    laya_choice_min_margin: float = 0.20
    laya_noul_default_threshold: float = 0.55
    laya_ambiguity_abstain_threshold: float = 1.6
    laya_allow_llm_fallback: bool = True
    laya_experimental_mode: bool = True
    laya_criteria_lang: Literal["es", "en"] = "en"

    # Model profile files
    dev_models_config_path: str = str(BACKEND_ROOT / "config" / "models.development.yaml")
    prod_models_config_path: str = str(BACKEND_ROOT / "config" / "models.production.h200.yaml")

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def laya_effective_enabled(self) -> bool:
        if self.environment == "test":
            return self.laya_enabled and self.laya_enable_in_test
        return self.laya_enabled

    @property
    def active_models_config_path(self) -> Path:
        if self.environment == "production":
            return Path(self.prod_models_config_path)
        return Path(self.dev_models_config_path)


@lru_cache
def get_settings() -> Settings:
    return Settings()
