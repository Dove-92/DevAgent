"""Independent local configuration; importing this module opens no connections."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="forbid",
        hide_input_in_errors=True,
    )

    app_env: str = "local"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8010, ge=1, le=65535)
    app_debug: bool = False
    frontend_host: str = "127.0.0.1"
    frontend_port: int = Field(default=3001, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    db_host: str = "127.0.0.1"
    db_port: int = Field(default=5433, ge=1, le=65535)
    db_name: Literal["devagent"] = "devagent"
    db_user: Literal["devagent_user"] = "devagent_user"
    db_password: SecretStr = Field(min_length=24)

    milvus_host: str = "127.0.0.1"
    milvus_port: int = Field(default=19531, ge=1, le=65535)
    milvus_collection: Literal["devagent_code"] = "devagent_code"

    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model_chat: str = "deepseek-v4-flash"
    deepseek_api_key: SecretStr | None = Field(default=None, min_length=1)
    llm_temperature: float = Field(default=0.0, ge=0, le=2, allow_inf_nan=False)
    llm_max_tokens: int = Field(default=2048, ge=1, le=32768)
    llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    llm_connect_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    deepseek_disable_thinking: bool = True

    bge_m3_model_path: Path
    reranker_model_path: Path
    hf_hub_offline: bool = True
    transformers_offline: bool = True
    repo_allowed_roots: tuple[Path, ...] = (PROJECT_ROOT / "data" / "repositories",)
    public_repository_ids: tuple[UUID, ...] = ()
    rag_relevance_threshold: float = Field(default=0.75, ge=0, le=1, allow_inf_nan=False)

    jwt_secret_key: SecretStr = Field(min_length=32)
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=60, ge=1, le=1440)
    jwt_issuer: Literal["devagent"] = "devagent"
    jwt_audience: Literal["devagent-ui"] = "devagent-ui"
    mcp_api_key: SecretStr = Field(min_length=32)

    @field_validator("deepseek_api_key", mode="before")
    @classmethod
    def empty_model_key_is_unconfigured(cls, value):
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        return None if raw is None or isinstance(raw, str) and not raw.strip() else value

    @field_validator("hf_hub_offline", "transformers_offline")
    @classmethod
    def require_offline_mode(cls, value: bool) -> bool:
        if not value:
            raise ValueError("local model offline mode must remain enabled")
        return value

    @field_validator("bge_m3_model_path", "reranker_model_path")
    @classmethod
    def require_local_absolute_path(cls, value: Path) -> Path:
        if not value.is_absolute() or not value.is_dir():
            raise ValueError("model path must be an existing absolute local directory")
        return value.resolve()

    @field_validator("repo_allowed_roots")
    @classmethod
    def absolute_repository_roots(cls, value):
        if any(not path.is_absolute() for path in value):
            raise ValueError("repository allowlist roots must be absolute")
        return value  # Existence/link checks happen on access, not health startup.

    @model_validator(mode="after")
    def validate_local_resources(self) -> "Settings":
        for path, weight in (
            (self.bge_m3_model_path, "pytorch_model.bin"),
            (self.reranker_model_path, "model.safetensors"),
        ):
            if not all((path / name).is_file() for name in (weight, "config.json", "tokenizer_config.json")):
                raise ValueError("local model weight/config/tokenizer files are required")
        if self.jwt_secret_key.get_secret_value() == self.mcp_api_key.get_secret_value():
            raise ValueError("JWT and MCP secrets must be independent")
        if self.llm_connect_timeout_seconds > self.llm_timeout_seconds:
            raise ValueError("LLM connect timeout cannot exceed the request timeout")
        return self

    @property
    def llm_configured(self) -> bool:
        return self.deepseek_api_key is not None

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    @property
    def milvus_uri(self) -> str:
        return f"http://{self.milvus_host}:{self.milvus_port}"

    @property
    def cors_origins(self) -> list[str]:
        return [f"http://{self.frontend_host}:{self.frontend_port}"]

    @property
    def frontend_api_base_url(self) -> str:
        return f"http://{self.app_host}:{self.app_port}"

    @property
    def dev_tools_mcp_url(self) -> str:
        return f"{self.frontend_api_base_url}/mcp/dev-tools/mcp"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # Apply before any model library import; never fall back to remote downloads.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    return settings
