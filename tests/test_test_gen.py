"""Offline contracts/branches only; real execution lives in opt-in integration tests."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents.contracts import ExecutionContext
from backend.agents.test_gen import nodes
from backend.agents.test_gen.graph import run_test_gen
from backend.agents.test_gen.state import TestGenInput as GenInput, ExecutionResult, JUnitCounts
from backend.core import test_context, test_runner

SCENARIOS = [{"category": c, "description": c, "expected": "observable behavior"} for c in ("normal", "boundary", "exception")]
SOURCE = "raise RuntimeError('must not execute on host')\nclass Box:\n    def add(self, value): return value\ndef f(x): return x\n"
CODE = "from sample import f\ndef test_f():\n    assert f(1) == 1\n"


def test_parse_functions_classes_signatures_without_import_or_execution():
    result = test_context.parse_target("sample.py", SOURCE, "Box.add")
    assert result["module"] == "sample"
    assert [s["name"] for s in result["symbols"]] == ["Box", "Box.add", "f"]
    assert result["symbols"][1]["signature"] == "self, value"
    for path, source, symbol in [("a.md", SOURCE, None), ("a.py", "def :", None), ("a.py", SOURCE, "missing")]:
        with pytest.raises(Exception): test_context.parse_target(path, source, symbol)


@pytest.mark.parametrize("name", ["NUL.py", "con.py/f.py", "com1/a.py", "dir./f.py", "folder /a.py", "a|b.py"])
def test_snapshot_refuses_windows_devices_and_alias_paths(name):
    with pytest.raises(Exception) as error:
        test_context.portable_snapshot_path(name)
    assert error.value.code == "PATH_DENIED"
    assert test_context.portable_snapshot_path("src/验证.py") == "src/验证.py"


@pytest.mark.parametrize("code", ["def test_x(:", "assert True", "def test_x():\n assert True", "from sample import f\ndef test_x(): pass", "x" * 65537], ids=["syntax", "no-test", "no-import", "no-assert", "oversize"])
def test_static_invalid_tests_are_not_executed(code):
    assert test_context.validate_tests(code, "sample")


def test_valid_static_checks_are_not_a_security_or_execution_claim():
    assert test_context.validate_tests(CODE, "sample") is None
    with pytest.raises(ValidationError): nodes.GeneratedTests(scenarios=SCENARIOS[:2], generated_code=CODE)


def test_serialized_prompt_budget_counts_metadata_and_utf8_bytes():
    import json
    from backend.agents.test_gen.prompts import target_prompt
    assert json.loads(target_prompt({"source": SOURCE}, "identity").split("\n", 1)[1])["target"]["source"] == SOURCE
    with pytest.raises(Exception) as error:
        target_prompt({"symbols": ["中" * 24000]}, "identity")
    assert error.value.code == "TARGET_CONTEXT_LIMIT"


@pytest.mark.parametrize("body,expected", [('<testcase/>', (1, 0, 0, 0)),
    ('<testcase><failure/></testcase><testcase><error/></testcase><testcase><skipped/></testcase>', (0, 1, 1, 1)),
    ('', (0, 0, 0, 0))])
def test_junit_counts_from_cases_not_claimed_summary(body, expected):
    result = test_runner.parse_junit(f'<testsuites><testsuite tests="999">{body}</testsuite></testsuites>'.encode())
    assert tuple(result.model_dump().values()) == expected


@pytest.mark.parametrize("xml", [b'<!DOCTYPE x><testsuite/>', b'<!ENTITY x "a"><testsuite/>', b'<wrong/>', b'<bad', b'x' * (5 * 1024 * 1024 + 1)], ids=["doctype", "entity", "root", "malformed", "oversize"])
def test_invalid_or_oversized_junit_rejected(xml):
    with pytest.raises(Exception): test_runner.parse_junit(xml)


def test_fixed_create_arguments_cannot_accept_user_commands_or_extra_mounts(tmp_path):
    args = test_runner.create_arguments("sha256:"+"a"*64, tmp_path, uuid4())
    assert "--network=none" in args and "--cap-drop=ALL" in args and "--pull=never" in args
    assert "--read-only" in args and "--memory=512m" in args and "--pids-limit=128" in args
    assert args.count("--mount") == 2 and not any("docker.sock" in s for s in args)
    assert all("readonly" in args[i+1] for i, a in enumerate(args) if a == "--mount")
    assert "--log-driver=none" in args and "--env-file" not in args


def test_missing_or_changed_seccomp_fails_before_image_or_container(tmp_path, monkeypatch):
    path = tmp_path / "seccomp.json"
    monkeypatch.setattr(test_runner, "SECCOMP", path)
    with pytest.raises(Exception) as missing:
        test_runner.trusted_image()
    assert missing.value.code == "RUNNER_PROFILE"
    path.write_text('{"defaultAction":"SCMP_ACT_ALLOW"}')
    with pytest.raises(Exception) as changed:
        test_runner.trusted_image()
    assert changed.value.code == "RUNNER_PROFILE"


@pytest.mark.parametrize("field,value", [("User", "0"), ("NetworkMode", "bridge"), ("Privileged", True), ("Memory", 0), ("CapAdd", ["SYS_ADMIN"])])
def test_untrusted_container_policy_rejected_before_start(tmp_path, field, value):
    import json
    image = "sha256:" + "a"*64
    host = {"NetworkMode": "none", "Privileged": False, "CapAdd": [], "CapDrop": ["ALL"], "ReadonlyRootfs": True,
            "NanoCpus": 10**9, "Memory": 512*1024**2, "MemorySwap": 512*1024**2, "PidsLimit": 128,
            "SecurityOpt": ["no-new-privileges=true", "seccomp="+test_runner.SECCOMP.read_text()],
            "Tmpfs": {"/tmp": "rw,nosuid,nodev,noexec,size=67108864,mode=1777", "/results": "rw,nosuid,nodev,noexec,size=8388608,uid=10001,gid=10001,mode=0700"},
            "Ulimits": [{"Name":"fsize","Soft":8388608,"Hard":8388608},{"Name":"nofile","Soft":128,"Hard":128}],
            "PidMode": "", "IpcMode": "private", "LogConfig": {"Type": "none"}}
    info = {"Image": image, "HostConfig": host, "Config": {"User": "10001:10001", "Entrypoint": ["python", "-s", "/runner/entrypoint.py"], "Cmd": None, "Env": []},
            "Mounts": [{"Source": str(tmp_path/name), "Destination": dest, "RW": False, "Type": "bind"} for name,dest in [("workspace","/workspace"),("generated","/generated")]]}
    test_runner.validate_container(info, image, tmp_path)
    if field == "User": info["Config"][field] = value
    else: host[field] = value
    with pytest.raises(Exception) as error:
        test_runner.validate_container(info, image, tmp_path)
    assert error.value.code == "RUNNER_POLICY"


@pytest.fixture
def graph_setup(monkeypatch,legacy_snapshot_catalog):
    context = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    request = GenInput(repo_id=uuid4(), commit="a"*40, path="sample.py", expected_behavior="identity", session_id=context.session_id)
    reply = SimpleNamespace(value={"scenarios": SCENARIOS, "generated_code": CODE})
    called = []
    class Model:
        async def ainvoke(self, messages):
            called.append("llm")
            return reply.value
    monkeypatch.setattr(nodes, "get_test_model", lambda: Model())
    monkeypatch.setattr(nodes, "get_settings", lambda: SimpleNamespace(llm_timeout_seconds=1))
    monkeypatch.setattr(test_context, "load_target", lambda *a: test_context.parse_target("sample.py", SOURCE))
    monkeypatch.setattr(test_context, "save_artifact", lambda *a: {"report_id": str(context.request_id), "content_hash": "b"*64, "name": "test_generated.py"})
    def execute(*a, **kw):
        called.append("docker")
        return ExecutionResult(execution_status="passed", exit_code=0, counts=JUnitCounts(passed=1, failed=0, errors=0, skipped=0))
    monkeypatch.setattr(test_runner, "run_pytest", execute)
    return request, context, reply, called


@pytest.mark.asyncio
async def test_graph_one_structured_call_then_validated_execution(graph_setup):
    request, context, _, called = graph_setup
    result = await run_test_gen(request, context=context)
    assert result.status == "done" and result.data.execution.counts.passed == 1
    assert called == ["llm", "docker"]


@pytest.mark.asyncio
async def test_syntax_failed_preserves_artifact_without_runner_or_repair(graph_setup):
    request, context, reply, called = graph_setup
    reply.value["generated_code"] = "def test_(:"
    result = await run_test_gen(request, context=context)
    assert result.status == "failed" and result.data.execution.execution_status == "syntax_failed"
    assert result.data.artifact and called == ["llm"]


@pytest.mark.asyncio
async def test_context_identity_rejected_before_model(graph_setup):
    request, context, _, called = graph_setup
    request.session_id = uuid4()
    result = await run_test_gen(request, context=context)
    assert result.error.code == "INVALID_INPUT" and not called


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["timeout", "environment_error", "unverified", "test_failed"])
async def test_failure_states_do_not_become_success(graph_setup, monkeypatch, status):
    request, context, _, called = graph_setup
    values = {"execution_status": status}
    if status == "test_failed": values.update(exit_code=1, counts=JUnitCounts(passed=0, failed=1, errors=0, skipped=0))
    monkeypatch.setattr(test_runner, "run_pytest", lambda *a, **kw: ExecutionResult(**values))
    result = await run_test_gen(request, context=context)
    assert result.status == ("partial" if status in ("unverified", "test_failed") else "failed")
    assert called == ["llm"]


@pytest.mark.asyncio
async def test_cancel_waits_for_worker_cleanup_even_if_cleanup_raises(graph_setup, monkeypatch, caplog):
    import threading
    request, context, _, _ = graph_setup
    entered, finished = threading.Event(), threading.Event()
    def worker(*a, cancel, **kw):
        entered.set()
        assert cancel.wait(2)
        finished.set()
        raise RuntimeError("controlled cleanup failure")
    monkeypatch.setattr(test_runner, "run_pytest", worker)
    task = asyncio.create_task(nodes.execute_tests_node({"input": {"profile": request.profile}}, SimpleNamespace(context=context)))
    assert await asyncio.to_thread(entered.wait, 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()
    record = next(r for r in caplog.records if 'test_gen.cancel_cleanup_failed' in r.message)
    assert isinstance(record.exc_info[1], RuntimeError)
    assert str(record.exc_info[1]) == 'controlled cleanup failure' and record.exc_info[2] is not None
