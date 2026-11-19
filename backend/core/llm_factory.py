"""EduAgent factory/cache/structured-output pattern with owned, lazy HTTP clients."""

import hashlib
from threading import RLock
from typing import Any

import httpx
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from backend.config import Settings, get_settings
from backend.core.exceptions import InvalidInputError, LLMAPIError, MissingConfigError
from backend.core.logger import get_logger, register_secrets

logger = get_logger(__name__)
_AGENT_TYPES = {"code_review", "repo_qa", "test_gen", "bug_locator", "intent", "summarize"}


class LLMFactory:
    _instances: dict[tuple, BaseChatModel] = {}
    _http_client: httpx.Client | None = None
    _http_async_client: httpx.AsyncClient | None = None
    _lock = RLock()
    _closing = False

    @classmethod
    def _get_settings(cls) -> Settings:
        return get_settings()

    @classmethod
    def _require_key(cls, settings: Settings) -> str:
        if not settings.llm_configured:
            raise MissingConfigError("DEEPSEEK_API_KEY is not configured; model use is unavailable.")
        return settings.deepseek_api_key.get_secret_value()

    @classmethod
    def _build_model_kwargs(cls, settings: Settings) -> dict[str, Any]:
        api_key = cls._require_key(settings)
        register_secrets(settings)
        timeout = httpx.Timeout(settings.llm_timeout_seconds, connect=settings.llm_connect_timeout_seconds)
        # Preserve the original Windows proxy policy, but create no clients on import.
        if cls._http_client is None:
            cls._http_client = httpx.Client(trust_env=False, timeout=timeout)
        if cls._http_async_client is None:
            cls._http_async_client = httpx.AsyncClient(trust_env=False, timeout=timeout)
        return {
            "model": settings.deepseek_model_chat,
            "model_provider": "openai",
            "base_url": settings.deepseek_base_url,
            "api_key": api_key,
            "temperature": settings.llm_temperature,
            "timeout": timeout,
            "max_retries": 0,
            "http_client": cls._http_client,
            "http_async_client": cls._http_async_client,
            # ChatOpenAI renames its max_tokens field; keep the provider wire field.
            "extra_body": {
                "max_tokens": settings.llm_max_tokens,
                **({"thinking": {"type": "disabled"}} if settings.deepseek_disable_thinking else {}),
            },
        }

    @classmethod
    def get_llm(cls, agent_type: str, temperature: float | None = None, streaming: bool = False) -> BaseChatModel:
        if agent_type not in _AGENT_TYPES:
            raise InvalidInputError("Unknown model role.")
        settings = cls._get_settings()
        key = cls._require_key(settings)  # Fail before allocating clients, even if a model was cached.
        temperature = settings.llm_temperature if temperature is None else temperature
        if not 0 <= temperature <= 2:
            raise InvalidInputError("Temperature must be between 0 and 2.")
        cache_key = (
            settings.deepseek_model_chat, settings.deepseek_base_url, temperature, streaming,
            settings.llm_max_tokens, settings.llm_timeout_seconds, settings.llm_connect_timeout_seconds,
            settings.deepseek_disable_thinking, hashlib.sha256(key.encode()).hexdigest(),
        )
        with cls._lock:
            if cls._closing:
                raise LLMAPIError("Model HTTP clients are closing.", retryable=False)
            if cache_key not in cls._instances:
                try:
                    kwargs = cls._build_model_kwargs(settings)
                    kwargs.update(temperature=temperature, streaming=streaming)
                    cls._instances[cache_key] = init_chat_model(**kwargs)
                except Exception as exc:
                    logger.error("llm_factory.initialization_failed", error_type=type(exc).__name__)
                    raise LLMAPIError("Model initialization failed.", agent_type, retryable=False) from None
                logger.info("llm_factory.model_initialized", agent_type=agent_type, model=settings.deepseek_model_chat, streaming=streaming)
            return cls._instances[cache_key]

    @classmethod
    def get_structured_llm(cls, agent_type: str, output_schema: type[BaseModel], temperature: float | None = None) -> Runnable:
        return cls.get_llm(agent_type, temperature=temperature).with_structured_output(
            output_schema, method="function_calling",
        )

    @classmethod
    def clear_cache(cls) -> None:
        """Clear model references only; application shutdown must await aclose()."""
        with cls._lock:
            cls._instances.clear()

    @classmethod
    async def aclose(cls) -> None:
        with cls._lock:
            if cls._closing:
                raise LLMAPIError("HTTP client close is already in progress.", retryable=False)
            cls._closing = True
            cls._instances.clear()
            sync_client, async_client = cls._http_client, cls._http_async_client
        errors = []
        try:
            try:
                if async_client is not None:
                    await async_client.aclose()
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                try:
                    if sync_client is not None:
                        sync_client.close()
                except Exception as exc:
                    errors.append(type(exc).__name__)
        finally:
            with cls._lock:
                cls._http_client = None
                cls._http_async_client = None
                cls._closing = False
        if errors:
            logger.error("llm_factory.close_failed", error_types=errors)
            raise LLMAPIError("HTTP client shutdown failed.", retryable=False)


def get_llm(agent_type: str, temperature: float | None = None, streaming: bool = False) -> BaseChatModel:
    return LLMFactory.get_llm(agent_type, temperature=temperature, streaming=streaming)


def get_structured_llm(agent_type: str, output_schema: type[BaseModel], temperature: float | None = None) -> Runnable:
    return LLMFactory.get_structured_llm(agent_type, output_schema, temperature=temperature)
