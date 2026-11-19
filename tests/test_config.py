from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.config import PROJECT_ROOT, Settings


@pytest.fixture
def values(tmp_path, monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    embedding = tmp_path / "embedding"
    reranker = tmp_path / "reranker"
    for directory, weight in ((embedding, "pytorch_model.bin"), (reranker, "model.safetensors")):
        directory.mkdir()
        for name in (weight, "config.json", "tokenizer_config.json"):
            (directory / name).touch()
    return dict(
        _env_file=None,
        db_password="test-password-with-special-@:/#-characters",
        deepseek_api_key="test-api-key",
        jwt_secret_key="j" * 48,
        mcp_api_key="m" * 48,
        bge_m3_model_path=embedding,
        reranker_model_path=reranker,
    )


def test_safe_targets_and_url_password_encoding(values):
    s = Settings(**values)
    assert (s.db_name, s.db_user, s.milvus_collection) == ("devagent", "devagent_user", "devagent_code")
    assert s.database_url.password == values["db_password"]
    assert values["db_password"] not in str(s.database_url)
    assert s.cors_origins == ["http://127.0.0.1:3001"]
    assert s.dev_tools_mcp_url == "http://127.0.0.1:8010/mcp/dev-tools/mcp"


@pytest.mark.parametrize("field,value", [("db_name", "eduagent"), ("db_user", "eduagent_user"), ("milvus_collection", "knowledge_domain")])
def test_original_targets_rejected(values, field, value):
    values[field] = value
    with pytest.raises(ValidationError):
        Settings(**values)


@pytest.mark.parametrize("path", ["models/bge-m3", "remote/model-id"])
def test_relative_and_remote_model_paths_rejected(values, path):
    values["bge_m3_model_path"] = path
    with pytest.raises(ValidationError):
        Settings(**values)


def test_missing_weight_rejected(values):
    (values["bge_m3_model_path"] / "pytorch_model.bin").unlink()
    with pytest.raises(ValidationError):
        Settings(**values)


def test_secrets_redacted_and_independent(values):
    settings = Settings(**values)
    for name in ("db_password", "deepseek_api_key", "jwt_secret_key", "mcp_api_key"):
        assert values[name] not in repr(settings)
        assert values[name] not in settings.model_dump_json()
    values["mcp_api_key"] = values["jwt_secret_key"]
    with pytest.raises(ValidationError):
        Settings(**values)


def test_validation_error_hides_secret_input(values):
    values["jwt_secret_key"] = "sensitive-short-secret"
    with pytest.raises(ValidationError) as exc:
        Settings(**values)
    assert values["jwt_secret_key"] not in str(exc.value)


def test_environment_overrides_file_and_default_file_is_absolute(values, tmp_path, monkeypatch):
    env = tmp_path / "settings.env"
    env.write_text("APP_PORT=8010\n", encoding="utf-8")
    values["_env_file"] = env
    monkeypatch.setenv("APP_PORT", "8011")
    monkeypatch.chdir(tmp_path)
    assert Settings(**values).app_port == 8011
    assert Settings.model_config["env_file"] == PROJECT_ROOT / ".env"
    assert Path(Settings.model_config["env_file"]).is_absolute()


def test_dotenv_boolean_offline_flags(values, tmp_path):
    env = tmp_path / "offline.env"
    env.write_text("HF_HUB_OFFLINE=true\nTRANSFORMERS_OFFLINE=true\n", encoding="utf-8")
    values["_env_file"] = env
    assert Settings(**values).hf_hub_offline is True
    env.write_text("HF_HUB_OFFLINE=false\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(**values)
