import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = BACKEND_ROOT.parent

DEV_JWT_DEFAULT = "dev-only-insecure-secret-replace-before-staging-64chars-minimum-0001"
_INSECURE_MARKERS = (
    "dev-only",
    "replace_with",
    "changeme",
    "change_me",
    "insecure",
    "example",
    "nira_dev_",
)


def _resolve_env_files() -> tuple[str, ...]:
    explicit = os.getenv("NIRA_ENV_FILE", "").strip()
    if explicit:
        return (explicit,)
    env_name = os.getenv("ENVIRONMENT", "development").strip().lower()
    if env_name == "production":
        return (str(WORKSPACE_ROOT / ".env.production"), str(WORKSPACE_ROOT / ".env"))
    if env_name == "test":
        return ()
    return (str(WORKSPACE_ROOT / ".env.development"), str(WORKSPACE_ROOT / ".env"))


def _has_insecure_marker(value: str | None) -> bool:
    if not value:
        return True
    lowered = value.strip().lower()
    return any(marker in lowered for marker in _INSECURE_MARKERS)


class Settings(BaseSettings):
    """Environment-driven application configuration."""

    model_config = SettingsConfigDict(
        env_file=_resolve_env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Literal["development", "production", "test"] = "development"
    app_name: str = "NIRA SPACE"
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    # Model profile & local GPU budget
    dev_model_profile: Literal["dev-minimal", "dev-standard", "dev-rtx5080"] = "dev-minimal"
    prod_model_profile: str = "prod-h200-dual"
    local_gpu_max_vram_gb: float = 8.0
    local_max_concurrent_medium_models: int = 1

    # API & Security
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128"
    jwt_secret_key: str = DEV_JWT_DEFAULT
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_refresh_token_expire_days: int = 7
    rate_limit_default_rpm: int = 120
    auth_rate_limit_rpm: int = 20
    rate_limit_backend: Literal["redis", "memory"] = "redis"
    allow_public_registration: bool | None = None
    admin_bootstrap_token: str | None = None
    enable_api_docs: bool | None = None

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
    vllm_api_key: str | None = None
    vllm_prime_endpoint: str = ""
    vllm_code_endpoint: str = ""
    vllm_vision_endpoint: str = ""
    vllm_timeout_seconds: float = 120.0
    tei_endpoint: str = ""
    rerank_endpoint: str = ""
    diffusers_endpoint: str = ""
    wan_endpoint: str = ""
    asr_endpoint: str = ""
    tts_endpoint: str = ""
    media_timeout_seconds: float = 300.0
    video_modality_enabled: bool = False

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
    def trusted_proxy_networks(self) -> list[str]:
        return [c.strip() for c in self.trusted_proxy_cidrs.split(",") if c.strip()]

    @property
    def active_model_profile(self) -> str:
        if self.environment == "production":
            return self.prod_model_profile
        return self.dev_model_profile

    @property
    def public_registration_enabled(self) -> bool:
        if self.allow_public_registration is not None:
            return self.allow_public_registration
        return self.environment != "production"

    @property
    def api_docs_enabled(self) -> bool:
        if self.enable_api_docs is not None:
            return self.enable_api_docs
        return self.environment != "production"

    @property
    def vllm_endpoints(self) -> dict[str, str]:
        candidates = {
            "vllm_prime": self.vllm_prime_endpoint or os.getenv("VLLM_PRIME_ENDPOINT", ""),
            "vllm_code": self.vllm_code_endpoint or os.getenv("VLLM_CODE_ENDPOINT", ""),
            "vllm_vision": self.vllm_vision_endpoint or os.getenv("VLLM_VISION_ENDPOINT", ""),
        }
        return {k: v.strip() for k, v in candidates.items() if v and v.strip()}

    @property
    def laya_effective_enabled(self) -> bool:
        if self.environment == "test":
            return self.laya_enabled and self.laya_enable_in_test
        return self.laya_enabled

    @property
    def active_models_config_path(self) -> Path:
        if self.environment == "production":
            return Path(self.prod_models_config_path)
        default_dev = str(BACKEND_ROOT / "config" / "models.development.yaml")
        if (
            self.dev_model_profile == "dev-rtx5080"
            and self.dev_models_config_path == default_dev
        ):
            return BACKEND_ROOT / "config" / "models.rtx5080.yaml"
        return Path(self.dev_models_config_path)

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        if self.environment != "production":
            return self

        errors: list[str] = []
        if (
            self.jwt_secret_key == DEV_JWT_DEFAULT
            or len(self.jwt_secret_key.strip()) < 32
            or _has_insecure_marker(self.jwt_secret_key)
        ):
            errors.append("JWT_SECRET_KEY must be a non-default secret of at least 32 characters")

        if "sqlite" in self.database_url.lower() or _has_insecure_marker(self.database_url):
            errors.append("DATABASE_URL must point to PostgreSQL without dev/placeholder secrets")

        parsed_redis = urlparse(self.redis_url)
        if not parsed_redis.password or _has_insecure_marker(self.redis_url):
            errors.append("REDIS_URL must include a strong non-default password")

        if self.object_store_backend == "minio" and (
            _has_insecure_marker(self.minio_root_user)
            or _has_insecure_marker(self.minio_root_password)
            or len(self.minio_root_password.strip()) < 12
        ):
            errors.append("MINIO_ROOT_USER/MINIO_ROOT_PASSWORD must use strong prod values")

        if not self.cors_origins or "*" in self.cors_origins:
            errors.append("ALLOWED_ORIGINS must list explicit origins without '*'")
        elif any(
            "localhost" in o.lower() or "127.0.0.1" in o.lower()
            for o in self.cors_origins
        ):
            errors.append("ALLOWED_ORIGINS must not contain localhost/127.0.0.1 in production")

        if self.vllm_enabled:
            if (
                not self.vllm_api_key
                or len(self.vllm_api_key.strip()) < 16
                or _has_insecure_marker(self.vllm_api_key)
            ):
                errors.append("VLLM_API_KEY must be >= 16 characters when VLLM_ENABLED=true")
            if not self.vllm_endpoints:
                errors.append("At least one VLLM_*_ENDPOINT must be configured in production")

        if self.admin_bootstrap_token is not None and self.admin_bootstrap_token.strip():
            tok = self.admin_bootstrap_token.strip()
            if len(tok) < 24 or _has_insecure_marker(tok):
                errors.append("ADMIN_BOOTSTRAP_TOKEN must be >= 24 chars without placeholders")

        if errors:
            raise ValueError("Invalid production configuration: " + "; ".join(errors))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
