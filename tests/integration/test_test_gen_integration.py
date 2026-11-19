"""Real Docker evidence. Live generation additionally requires explicit opt-in."""
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, text

from backend.agents.contracts import ExecutionContext
from backend.agents.test_gen.state import TestGenInput as GenInput
from backend.config import PROJECT_ROOT, get_settings
from backend.core import test_context, test_runner
from backend.core.repo_access import RepositoryCatalog, GitRepository
from backend.db.models import User
from scripts.prepare_demo_repository import prepare_demo_repository

pytestmark = pytest.mark.integration
DOCKER_ENABLED = os.environ.get("DEVAGENT_RUN_DOCKER_TESTS") == "1"
LIVE_ENABLED = os.environ.get("DEVAGENT_RUN_LIVE_TEST_GEN") == "1"


def append_record(name, value):
    path = PROJECT_ROOT / "docs/environment_checks" / name
    records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    records.append(value)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture
def repository_context(monkeypatch):
    password = os.environ.get("DEVAGENT_TEST_OWNER_PASSWORD")
    if not password:
        pytest.skip("Explicit process-only Owner fixture password required")
    settings = get_settings()
    engine = create_engine(settings.database_url.set(drivername="postgresql+psycopg", username="eduagent_user", password=password), hide_parameters=True)
    root, user = prepare_demo_repository(), uuid4()
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(insert(User).values(id=user, username="testgen_"+uuid4().hex, password_hash="rollback-fixture-not-a-login"))
                connection.execute(text("SET LOCAL ROLE devagent_user"))
                class BorrowedConnection:
                    def execute(self, *a, **kw): return connection.execute(*a, **kw)
                    def scalar(self, *a, **kw): return connection.scalar(*a, **kw)
                    def commit(self): pass
                    def rollback(self): pass
                class BorrowedEngine:
                    @contextmanager
                    def connect(self): yield BorrowedConnection()
                    def dispose(self): pass
                borrowed = BorrowedEngine()
                def catalog(): return RepositoryCatalog(settings, engine=borrowed)
                monkeypatch.setattr(test_context, "get_catalog", catalog)
                monkeypatch.setattr(test_runner, "get_catalog", catalog)
                repo = catalog().register(root, "testgen-"+uuid4().hex, user)
                commit = GitRepository(root, settings.repo_allowed_roots).clean_head()
                yield SimpleNamespace(root=root, repo_id=repo, user_id=user, commit=commit,
                                      settings=settings, connection=connection)
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def request_context(ctx):
    context = ExecutionContext(user_id=ctx.user_id, session_id=uuid4(), request_id=uuid4())
    request = GenInput(repo_id=ctx.repo_id, session_id=context.session_id, commit=ctx.commit,
        path="accounts.py", expected_behavior="Duplicate usernames raise ValueError.")
    return request, context


def execute_code(ctx, code):
    request, context = request_context(ctx)
    target = test_context.load_target(request, context)
    artifact = test_context.save_artifact(request, context, target, code)
    try:
        result = test_runner.run_pytest(context.request_id, context=context)
        record = {"report_id": str(context.request_id), "artifact": artifact,
                  "execution": result.model_dump(mode="json"), "model_generated": False}
    except Exception as exc:
        append_record("s4_docker_cases.json", {"report_id": str(context.request_id), "error_code": getattr(exc, "code", type(exc).__name__)})
        raise
    append_record("s4_docker_cases.json", record)
    assert subprocess.run(["docker", "inspect", str((test_context.artifact_directory(context.request_id)/"run.cid").read_text()).strip()], capture_output=True).returncode != 0
    return result, context, artifact


@pytest.mark.skipif(not DOCKER_ENABLED, reason="Explicit Docker opt-in required")
def test_real_runner_isolation(repository_context):
    code = '''import os, pathlib, socket
import pytest
from accounts import normalize_username
def test_isolation():
    assert normalize_username(" A ") == "a"
    assert os.getuid() == 10001
    status = pathlib.Path("/proc/self/status").read_text()
    assert "Seccomp:\\t2" in status and "NoNewPrivs:\\t1" in status
    assert not pathlib.Path("/var/run/docker.sock").exists()
    assert not pathlib.Path("/workspace/.env").exists()
    assert not any("SECRET" in key or "API_KEY" in key or "PASSWORD" in key for key in os.environ)
    with pytest.raises(OSError): pathlib.Path("/workspace/forbidden.txt").write_text("x")
    with pytest.raises(OSError): pathlib.Path("/generated/forbidden.txt").write_text("x")
    with pytest.raises(OSError): pathlib.Path("/runner/forbidden.txt").write_text("x")
    with pytest.raises(OSError):
        with socket.create_connection(("1.1.1.1",443), timeout=.2): pass
'''
    result, _, _ = execute_code(repository_context, code)
    assert result.execution_status == "passed", result.model_dump()


@pytest.mark.skipif(not DOCKER_ENABLED, reason="Explicit Docker opt-in required")
@pytest.mark.parametrize("code,expected", [
    ("from accounts import normalize_username\ndef test_failure(): assert False", "test_failed"),
    ("import definitely_missing_dependency\ndef test_missing(): assert True", "environment_error"),
    ("import pytest\n@pytest.mark.skip(reason='fixture')\ndef test_skip(): assert True", "unverified"),
    ("from accounts import normalize_username\nx=1", "unverified"),
    ("from accounts import normalize_username\ndef test_flood():\n print('x'*1200000)\n assert False", "environment_error"),
])
def test_real_nonpassing_cases(repository_context, code, expected):
    result, _, _ = execute_code(repository_context, code)
    assert result.execution_status == expected, result.model_dump()


@pytest.mark.skipif(not DOCKER_ENABLED, reason="Explicit Docker opt-in required")
def test_real_timeout_and_oom(repository_context, monkeypatch):
    monkeypatch.setattr(test_runner, "TIMEOUT_SECONDS", 2)  # Shorter trusted test budget, same kill/cleanup path.
    result, _, _ = execute_code(repository_context, "from accounts import normalize_username\nimport time\ndef test_timeout():\n time.sleep(30)\n assert True")
    assert result.execution_status == "timeout"
    monkeypatch.setattr(test_runner, "TIMEOUT_SECONDS", 60)
    result, context, _ = execute_code(repository_context, "from accounts import normalize_username\ndef test_oom():\n x=bytearray(2*1024**3)\n assert x")
    evidence = json.loads((test_context.artifact_directory(context.request_id)/"execution_evidence.json").read_text())
    assert result.execution_status == "environment_error"
    assert evidence["state"]["OOMKilled"] or evidence["state"]["ExitCode"] == 137 or "MemoryError" in result.log_summary


@pytest.mark.skipif(not DOCKER_ENABLED, reason="Explicit Docker opt-in required")
def test_artifact_tampering_wrong_user_and_duplicate_run_rejected(repository_context):
    ctx = repository_context
    request, context = request_context(ctx)
    target = test_context.load_target(request, context)
    test_context.save_artifact(request, context, target, "from accounts import normalize_username\ndef test_x(): assert True")
    other = context.model_copy(update={"user_id": uuid4()})
    with pytest.raises(Exception): test_runner.run_pytest(context.request_id, context=other)
    path = test_context.artifact_directory(context.request_id)
    (path / "generated/test_generated.py").write_text("raise Exception('tampered')", encoding="utf-8")
    with pytest.raises(Exception): test_runner.run_pytest(context.request_id, context=context)
    assert not (path / "run.cid").exists()


LIVE_TARGETS = [
    ("accounts.py", "normalize_username", "Trim whitespace and lowercase all usernames, including uppercase/mixed case. Empty/whitespace-only string returns empty string. None raises AttributeError."),
    ("accounts.py", "AccountStore.create", "Create and save a nonempty username/hash. Duplicate username raises ValueError without overwriting existing hash; blank or whitespace-only username raises ValueError."),
    ("accounts.py", "AccountStore.authenticate", "After create, matching hash returns True; wrong hash and missing user return False. Empty strings are valid comparison data; unhashable username raises TypeError."),
    ("retry_policy.py", "should_retry", "Only 429/500/502/503/504 and attempt<2 return True. attempt=2 or larger returns False; other statuses return False. An unhashable status raises TypeError."),
    ("accounts.py", "AccountStore", "Exercise create/authenticate lifecycle, successful and failed authentication, duplicate creation never overwrites the saved hash, blank creation raises ValueError, missing user authenticates False."),
]


def commit_fixture(root, message):
    assert root.resolve().is_relative_to((PROJECT_ROOT / "data/repositories").resolve())
    common = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={root/'.empty-hooks'}",
              "-c", "user.name=DevAgent Test", "-c", "user.email=test@devagent.invalid", "-C", str(root)]
    subprocess.run([*common, "add", "accounts.py"], check=True, capture_output=True)
    subprocess.run([*common, "commit", "-qm", message], check=True, capture_output=True)


@pytest.mark.asyncio
@pytest.mark.skipif(not (DOCKER_ENABLED and LIVE_ENABLED), reason="Explicit Docker and DeepSeek opt-in required")
async def test_real_deepseek_five_targets_and_same_test_bug_pair(repository_context):
    from scripts.test_gen import generate
    from backend.core.logger import configure_logging
    ctx = repository_context
    configure_logging(ctx.settings)
    code_for_pair = None
    for path, symbol, expected in LIVE_TARGETS:
        request, context = request_context(ctx)
        request.path, request.symbol, request.expected_behavior = path, symbol, expected
        result = await generate(request, context)
        append_record("s4_test_gen_live.json", {"case": symbol, "mock_models": False, "report_id": str(context.request_id),
            "response": result.model_dump(mode="json")})
        assert result.status == "done", result.model_dump()
        assert result.data.execution.counts.passed > 0
        if symbol == "normalize_username":
            code_for_pair = (test_context.artifact_directory(context.request_id)/"generated/test_generated.py").read_text(encoding="utf-8")
    source_path = ctx.root / "accounts.py"
    source = source_path.read_text(encoding="utf-8")
    for bug, expected_status in [(True, "test_failed"), (False, "passed")]:
        source_path.write_text(source.replace("value.strip().lower()", "value.strip()") if bug else source, encoding="utf-8", newline="\n")
        commit_fixture(ctx.root, "Introduce lowercasing regression" if bug else "Restore lowercase behavior")
        ctx.commit = GitRepository(ctx.root, ctx.settings.repo_allowed_roots).clean_head()
        request, context = request_context(ctx)
        target = test_context.load_target(request, context)
        artifact = test_context.save_artifact(request, context, target, code_for_pair)
        result = await asyncio.to_thread(test_runner.run_pytest, context.request_id, context=context)
        append_record("s4_test_gen_live.json", {"case": "bug" if bug else "fixed", "same_test_sha256": hashlib.sha256(code_for_pair.encode()).hexdigest(),
            "commit": ctx.commit, "artifact": artifact, "execution": result.model_dump(mode="json")})
        assert result.execution_status == expected_status, result.model_dump()
