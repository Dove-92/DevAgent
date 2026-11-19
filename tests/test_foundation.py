"""Offline infrastructure tests; fake credentials/weights, no live model calls."""

import io
import json
import logging
import socket

import httpx
import pytest
import pytest_asyncio
from pydantic import BaseModel, SecretStr, ValidationError

from backend.config import Settings
from backend.core import llm_factory
from backend.core.exceptions import DevAgentBaseError, InvalidInputError, LLMAPIError, MissingConfigError
from backend.core.llm_factory import LLMFactory
from backend.core.logger import configure_logging, get_logger, redact, request_id_context


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny_network(*args, **kwargs):
        raise AssertionError("Live networking is forbidden in offline unit tests")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def config_values(tmp_path):
    embedding, reranker = tmp_path / "embedding", tmp_path / "reranker"
    for directory, weight in ((embedding, "pytorch_model.bin"), (reranker, "model.safetensors")):
        directory.mkdir()
        for filename in (weight, "config.json", "tokenizer_config.json"):
            (directory / filename).touch()
    return dict(
        _env_file=None, db_password="offline-db-password-with-@:/#-characters",
        jwt_secret_key="offline-jwt-secret-" + "j" * 32,
        mcp_api_key="offline-mcp-secret-" + "m" * 32,
        deepseek_api_key="offline-model-key-123456789",
        deepseek_base_url="https://llm.invalid/v1", deepseek_model_chat="offline-model-v2",
        bge_m3_model_path=embedding, reranker_model_path=reranker,
    )


@pytest_asyncio.fixture(autouse=True)
async def close_factory():
    await LLMFactory.aclose()
    yield
    await LLMFactory.aclose()


@pytest.fixture
def config(config_values, monkeypatch):
    settings = Settings(**config_values)
    monkeypatch.setattr(LLMFactory, "_get_settings", classmethod(lambda cls: settings))
    return settings


@pytest.fixture
def log_output(config):
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    names = ["sqlalchemy.engine", "sqlalchemy.pool", "httpx", "httpcore", "openai"]
    levels = {name: logging.getLogger(name).level for name in names}
    root.handlers = []
    output = io.StringIO()
    configure_logging(config, stream=output)
    try:
        yield output
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers, root.level = handlers, level
        for name, old_level in levels.items():
            logging.getLogger(name).setLevel(old_level)


def test_missing_key_allows_configuration(config_values):
    config_values.pop("deepseek_api_key")
    settings = Settings(**config_values)
    assert not settings.llm_configured
    assert settings.deepseek_api_key is None
    assert settings.app_port == 8010


@pytest.mark.parametrize("value", [None, "", "   ", SecretStr("")])
def test_empty_key_is_unconfigured(config_values, value):
    config_values["deepseek_api_key"] = value
    assert not Settings(**config_values).llm_configured


def test_empty_environment_key_overrides_dotenv(config_values, tmp_path, monkeypatch):
    config_values.pop("deepseek_api_key")
    env = tmp_path / "settings.env"
    env.write_text("DEEPSEEK_API_KEY=unused-file-key\n", encoding="utf-8")
    config_values["_env_file"] = env
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    assert not Settings(**config_values).llm_configured


@pytest.mark.parametrize("name", ["jwt_secret_key", "mcp_api_key"])
def test_auth_keys_remain_required(config_values, name):
    config_values.pop("deepseek_api_key")
    config_values.pop(name)
    with pytest.raises(ValidationError):
        Settings(**config_values)


def test_missing_key_rejected_before_client_allocation(config_values, monkeypatch):
    config_values.pop("deepseek_api_key")
    settings = Settings(**config_values)
    monkeypatch.setattr(LLMFactory, "_get_settings", classmethod(lambda cls: settings))
    with pytest.raises(MissingConfigError, match="DEEPSEEK_API_KEY") as exc:
        LLMFactory.get_llm("repo_qa")
    assert exc.value.code == "MISSING_CONFIG" and not exc.value.retryable
    assert LLMFactory._http_client is None and LLMFactory._http_async_client is None
    assert not LLMFactory._instances


def test_timeout_relationship_validated(config_values):
    config_values.update(llm_timeout_seconds=5, llm_connect_timeout_seconds=6)
    with pytest.raises(ValidationError, match="connect timeout"):
        Settings(**config_values)


def test_model_cache_and_structured_output(config, monkeypatch):
    initialized, structured = [], []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            structured.append((schema, kwargs))
            return self

    def initialize(**kwargs):
        initialized.append(kwargs)
        return Model()

    class Output(BaseModel):
        answer: str

    monkeypatch.setattr(llm_factory, "init_chat_model", initialize)
    first = LLMFactory.get_llm("repo_qa")
    assert LLMFactory.get_llm("repo_qa") is first
    assert LLMFactory.get_structured_llm("code_review", Output) is first
    assert structured == [(Output, {"method": "function_calling"})]
    assert len(initialized) == 1
    assert LLMFactory.get_llm("repo_qa", streaming=True) is not first
    assert initialized[-1]["streaming"] is True
    assert LLMFactory.get_llm("test_gen", temperature=0.4) is not first
    assert initialized[-1]["temperature"] == 0.4


def test_invalid_role_and_temperature_rejected(config):
    with pytest.raises(InvalidInputError):
        LLMFactory.get_llm("unknown")
    for value in [-1, 3, float("nan")]:
        with pytest.raises(InvalidInputError):
            LLMFactory.get_llm("repo_qa", temperature=value)


def test_initialization_failure_is_safe(config, monkeypatch, log_output):
    def fail(**kwargs):
        raise ValueError("Unsafe upstream message " + kwargs["api_key"])

    monkeypatch.setattr(llm_factory, "init_chat_model", fail)
    with pytest.raises(LLMAPIError, match="initialization failed") as exc:
        LLMFactory.get_llm("repo_qa")
    assert not exc.value.retryable and exc.value.__suppress_context__
    assert config.deepseek_api_key.get_secret_value() not in str(exc.value)
    assert config.deepseek_api_key.get_secret_value() not in log_output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("disable_thinking", [True, False])
async def test_actual_adapter_payload_and_client_closure(config_values, monkeypatch, disable_thinking):
    config_values.update(llm_temperature=0.35, llm_max_tokens=321, llm_timeout_seconds=9, llm_connect_timeout_seconds=2, deepseek_disable_thinking=disable_thinking)
    settings = Settings(**config_values)
    monkeypatch.setattr(LLMFactory, "_get_settings", classmethod(lambda cls: settings))
    requests = []

    def reply(request):
        requests.append(request)
        assert request.url.host == "llm.invalid"
        return httpx.Response(200, json={
            "id": "offline-response", "object": "chat.completion", "created": 1,
            "model": settings.deepseek_model_chat,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "offline reply"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    sync = httpx.Client(transport=httpx.MockTransport(reply))
    asynchronous = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(LLMFactory, "_http_client", sync)
    monkeypatch.setattr(LLMFactory, "_http_async_client", asynchronous)
    model = LLMFactory.get_llm("repo_qa")
    assert (await model.ainvoke("offline fixture")).content == "offline reply"
    assert model.invoke("offline fixture").content == "offline reply"
    assert len(requests) == 2
    for request in requests:
        body = json.loads(request.content)
        assert body["model"] == "offline-model-v2"
        assert body["temperature"] == 0.35
        assert body["max_tokens"] == 321 and "max_completion_tokens" not in body
        if disable_thinking:
            assert body["thinking"] == {"type": "disabled"}
        else:
            assert "thinking" not in body
        assert "extra_body" not in body and "model_kwargs" not in body
        assert request.headers["Authorization"] == "Bearer " + settings.deepseek_api_key.get_secret_value()
        assert request.extensions["timeout"]["read"] == 9
        assert request.extensions["timeout"]["connect"] == 2
    await LLMFactory.aclose()
    assert sync.is_closed and asynchronous.is_closed
    assert not LLMFactory._instances
    assert LLMFactory._http_client is None and LLMFactory._http_async_client is None
    await LLMFactory.aclose()  # Idempotent when there are no active clients.


def test_cached_model_does_not_bypass_current_settings(config, config_values, monkeypatch):
    initialized = []

    def initialize(**kwargs):
        initialized.append(kwargs)
        return object()

    monkeypatch.setattr(llm_factory, "init_chat_model", initialize)
    first = LLMFactory.get_llm("repo_qa")
    config_values.update(deepseek_model_chat="another-offline-model", deepseek_base_url="https://second.invalid/v1")
    changed = Settings(**config_values)
    monkeypatch.setattr(LLMFactory, "_get_settings", classmethod(lambda cls: changed))
    assert LLMFactory.get_llm("repo_qa") is not first
    assert initialized[-1]["model"] == "another-offline-model"
    assert initialized[-1]["base_url"] == "https://second.invalid/v1"
    changed.deepseek_api_key = None
    with pytest.raises(MissingConfigError):
        LLMFactory.get_llm("repo_qa")


@pytest.mark.asyncio
async def test_sync_client_closes_even_if_async_close_fails(config, monkeypatch):
    sync = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

    class FailingAsyncClient:
        async def aclose(self):
            raise RuntimeError("private close failure")

    monkeypatch.setattr(LLMFactory, "_http_client", sync)
    monkeypatch.setattr(LLMFactory, "_http_async_client", FailingAsyncClient())
    with pytest.raises(LLMAPIError, match="shutdown failed"):
        await LLMFactory.aclose()
    assert sync.is_closed
    assert not LLMFactory._closing


def test_structured_and_positional_logs_are_redacted(config, log_output):
    logger = get_logger("devagent.test")
    private = ["opaque-header-value", "cookie-session-value", "arbitrary-password-value", "query-api-key-value"]
    with request_id_context("request-123"):
        logger.info("request.checked", headers={"Authorization": "Bearer " + private[0], "Cookie": private[1]}, password=private[2], status=200)
        logger.warning("GET %s", "https://service.invalid/?api_key=" + private[3])
        logger.error("database %s", "postgresql://username:url-password@localhost/devagent")
        logger.info("configured %s", config.deepseek_api_key.get_secret_value())
    output = log_output.getvalue()
    for value in private + ["url-password", config.deepseek_api_key.get_secret_value()]:
        assert value not in output
    assert "request-123" in output and "status=200" in output
    assert "[REDACTED]" in output


def test_third_party_and_traceback_text_redacted(config, log_output):
    key = config.deepseek_api_key.get_secret_value()
    logging.getLogger("external").warning("Authorization: Bearer opaque-third-party-token")
    try:
        raise RuntimeError("private " + key)
    except RuntimeError:
        get_logger("devagent.test").error("request.failed", exc_info=True)
    output = log_output.getvalue()
    assert "opaque-third-party-token" not in output and key not in output
    assert "RuntimeError" in output


def test_exception_public_metadata_and_nested_secrets(config):
    value = DevAgentBaseError("password=hidden-value", "repo_qa", {"password": "private-detail"})
    public = value.to_dict()
    assert public["code"] == "DEVAGENT_ERROR" and not public["retryable"]
    assert "hidden-value" not in public["message"] and "details" not in public
    assert redact({"nested": {"MCP_API_KEY": "opaque"}, "key": SecretStr("opaque")}) == {
        "nested": {"MCP_API_KEY": "[REDACTED]"}, "key": "[REDACTED]",
    }
