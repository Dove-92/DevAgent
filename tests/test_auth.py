from datetime import datetime, timezone
from uuid import uuid4

import httpx
import jwt
import pytest
import pytest_asyncio
from sqlalchemy.exc import OperationalError

from backend.config import Settings
from backend.core.auth import create_access_token, decode_access_token, hash_password, verify_password
from backend.core.exceptions import AuthenticationError, InvalidInputError
from backend.db.models import User
from backend.dependencies import get_db
from backend.main import create_app
from scripts import seed_demo

PASSWORD = "offline-demo-password-1234"


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    embedding, reranker = tmp_path / "embedding", tmp_path / "reranker"
    for directory, weight in ((embedding, "pytorch_model.bin"), (reranker, "model.safetensors")):
        directory.mkdir()
        for name in (weight, "config.json", "tokenizer_config.json"):
            (directory / name).touch()
    return Settings(
        _env_file=None, db_password="offline-database-password-1234",
        jwt_secret_key="offline-auth-jwt-" + "j" * 40,
        mcp_api_key="offline-auth-mcp-" + "m" * 40,
        bge_m3_model_path=embedding, reranker_model_path=reranker,
        jwt_access_token_expire_minutes=5,
    )


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


def test_bcrypt_salt_and_verification(password_hash):
    assert password_hash.startswith("$2b$12$")
    assert hash_password(PASSWORD) != password_hash
    assert verify_password(PASSWORD, password_hash)
    assert not verify_password("wrong", password_hash)
    assert not verify_password(PASSWORD, "invalid-hash")


def test_utf8_byte_limit_prevents_bcrypt_prefix_collision():
    exact = "界" * 24
    hashed = hash_password(exact)
    assert verify_password(exact, hashed)
    assert not verify_password(exact + "x", hashed)
    with pytest.raises(InvalidInputError):
        hash_password(exact + "x")


@pytest.mark.parametrize("password", ["short", " " * 12, "a" * 73, "abc\x00defghijkl"])
def test_initial_password_policy(password):
    with pytest.raises(InvalidInputError):
        hash_password(password)


def test_jwt_roundtrip_and_settings_policy(config):
    user_id = uuid4()
    token = create_access_token(user_id, config)
    assert decode_access_token(token, config) == user_id
    claims = jwt.decode(token, config.jwt_secret_key.get_secret_value(), algorithms=["HS256"], audience=config.jwt_audience, issuer=config.jwt_issuer)
    assert claims["exp"] - claims["iat"] == 300
    assert claims["nbf"] == claims["iat"] and claims["sub"] == str(user_id)
    assert "role" not in claims and "password" not in claims


@pytest.mark.parametrize("case", ["expired", "wrong_key", "wrong_algorithm", "unsigned", "issuer", "audience", "audience_list", "missing_exp", "missing_iat", "missing_nbf", "missing_sub", "future_nbf", "future_iat", "bad_sub", "string_exp", "bool_iat"])
def test_invalid_tokens_share_one_public_error(config, case):
    now = int(datetime.now(timezone.utc).timestamp())
    claims = {"sub": str(uuid4()), "iat": now, "nbf": now, "exp": now + 300, "iss": config.jwt_issuer, "aud": config.jwt_audience}
    key, algorithm = config.jwt_secret_key.get_secret_value(), "HS256"
    if case == "expired": claims.update(iat=now-100, nbf=now-100, exp=now-1)
    elif case == "wrong_key": key = "wrong-signing-key-" + "x" * 40
    elif case == "wrong_algorithm": algorithm = "HS384"
    elif case == "unsigned": key, algorithm = "", "none"
    elif case == "issuer": claims["iss"] = "other-app"
    elif case == "audience": claims["aud"] = "other-client"
    elif case == "audience_list": claims["aud"] = [config.jwt_audience]
    elif case.startswith("missing_"): claims.pop(case.removeprefix("missing_"))
    elif case == "future_nbf": claims["nbf"] = now + 100
    elif case == "future_iat": claims["iat"] = now + 100
    elif case == "bad_sub": claims["sub"] = "not-a-uuid"
    elif case == "string_exp": claims["exp"] = str(now + 300)
    elif case == "bool_iat": claims["iat"] = True
    token = jwt.encode(claims, key, algorithm=algorithm)
    with pytest.raises(AuthenticationError) as exc:
        decode_access_token(token, config)
    assert exc.value.code == "UNAUTHENTICATED"
    assert str(exc.value) == "Invalid authentication credentials."
    assert token not in str(exc.value)


@pytest.mark.parametrize("token", [None, "", "malformed", "a" * 4097])
def test_malformed_token_input(config, token):
    with pytest.raises(AuthenticationError):
        decode_access_token(token, config)


class FakeSession:
    def __init__(self, user):
        self.user, self.get_calls, self.unavailable = user, 0, False

    async def scalar(self, statement):
        if self.unavailable:
            raise OperationalError("private SQL", None, RuntimeError("private-database-password"))
        username = statement.compile().params["username_1"]
        return self.user if self.user and self.user.username == username else None

    async def get(self, model, identity):
        self.get_calls += 1
        return self.user if self.user and self.user.id == identity else None


@pytest_asyncio.fixture
async def api(config, password_hash):
    user = User(id=uuid4(), username="demo", password_hash=password_hash, is_active=True)
    db = FakeSession(user)
    app = create_app(config)

    async def database_override():
        yield db

    app.dependency_overrides[get_db] = database_override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, db, user


@pytest.mark.asyncio
async def test_login_and_current_user(api):
    client, db, user = api
    response = await client.post("/api/v1/auth/login", json={"username": "demo", "password": PASSWORD})
    assert response.status_code == 200 and response.json()["expires_in"] == 300
    assert response.headers["Cache-Control"] == "no-store"
    token = response.json()["access_token"]
    me = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})
    assert me.json() == {"id": str(user.id), "username": "demo", "is_active": True}
    assert "password_hash" not in me.text and "role" not in me.text
    assert response.headers["X-Request-ID"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unknown", "wrong_password", "disabled"])
async def test_login_failure_does_not_enumerate_accounts(api, case):
    client, db, user = api
    if case == "disabled": user.is_active = False
    username = "unknown" if case == "unknown" else "demo"
    password = "wrong" if case == "wrong_password" else PASSWORD
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json() == {"error": {"code": "UNAUTHENTICATED", "message": "Invalid authentication credentials."}}


@pytest.mark.asyncio
@pytest.mark.parametrize("authorization", [None, "Basic abc", "Bearer malformed"])
async def test_missing_or_invalid_bearer(api, authorization):
    client, db, user = api
    response = await client.get("/api/v1/auth/me", headers={"Authorization": authorization} if authorization else {})
    assert response.status_code == 401 and db.get_calls == 0


@pytest.mark.asyncio
async def test_disabled_or_removed_user_rejected_after_valid_signature(api, config):
    client, db, user = api
    token = create_access_token(user.id, config)
    user.is_active = False
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})).status_code == 401
    db.user = None
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})).status_code == 401


@pytest.mark.asyncio
async def test_expired_token_returns_uniform_401_before_database_lookup(api, config):
    client, db, user = api
    now = int(datetime.now(timezone.utc).timestamp())
    claims = {"sub": str(user.id), "iat": now-100, "nbf": now-100, "exp": now-1, "iss": config.jwt_issuer, "aud": config.jwt_audience}
    token = jwt.encode(claims, config.jwt_secret_key.get_secret_value(), algorithm="HS256")
    response = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 401 and db.get_calls == 0
    assert response.json()["error"]["code"] == "UNAUTHENTICATED" and token not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", ["sensitive-input-" * 10, "界" * 25])
async def test_validation_and_database_errors_hide_sensitive_input(api, caplog, secret):
    client, db, user = api
    invalid = await client.post("/api/v1/auth/login", json={"username": "demo", "password": secret})
    assert invalid.status_code == 422 and secret not in invalid.text
    assert "input" not in invalid.json()["error"]["fields"][0]
    db.unavailable = True
    unavailable = await client.post("/api/v1/auth/login", json={"username": "demo", "password": PASSWORD})
    assert unavailable.status_code == 503
    assert "private-database-password" not in unavailable.text + caplog.text
    assert PASSWORD not in invalid.text + unavailable.text + caplog.text


def test_seed_cli_confirmation_failure_never_opens_database(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["seed_demo", "--admin-user", "eduagent_user", "--username", "demo"])
    answers = iter(["owner-private-password", PASSWORD, "different-confirmation"])
    monkeypatch.setattr(seed_demo, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(seed_demo, "create_migration_engine", lambda *args: pytest.fail("Must not connect"))
    assert seed_demo.main() == 1
    output = capsys.readouterr().out
    assert "owner-private-password" not in output and PASSWORD not in output
