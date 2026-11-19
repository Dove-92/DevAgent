"""Contract assertions only: no real model/retrieval/pytest business claims."""

import json
import subprocess
import sys
from pathlib import Path
from typing import get_type_hints
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents import contracts as shared
from backend.agents.code_review import state as review
from backend.agents.repo_qa import state as qa
from backend.agents.test_gen import state as tg
from backend.agents.bug_locator import state as bug
from backend.agents.code_review.graph import run_review
from backend.agents.repo_qa.graph import run_repo_qa
from backend.agents.test_gen.graph import run_test_gen
from backend.agents.bug_locator.graph import run_bug_locator

REPO, SESSION, REPORT = uuid4(), uuid4(), uuid4()
COMMIT, HASH = "a" * 40, "b" * 64
INPUTS = [
    (review.ReviewInput, {"patch": "diff --git a/a.py b/a.py\n"}, run_review, "code_review"),
    (qa.RepoQAInput, {"repo_id": REPO, "session_id": SESSION, "question": "Where is login checked?"}, run_repo_qa, "repo_qa"),
    (tg.TestGenInput, {"repo_id": REPO, "commit": COMMIT, "path": "app/auth.py", "expected_behavior": "Reject an expired token."}, run_test_gen, "test_gen"),
    (bug.BugLocatorInput, {"repo_id": REPO, "traceback": "ValueError: invalid input"}, run_bug_locator, "bug_locator"),
]


def source(**updates):
    return shared.SourceRef(repository=REPO, commit=COMMIT, file_path="app/auth.py",
                            start_line=1, end_line=4, content_hash=HASH, **updates)


@pytest.mark.parametrize("schema,payload,entry,kind", INPUTS)
def test_requests_roundtrip_and_produce_concrete_json_schema(schema, payload, entry, kind):
    request = schema(**payload)
    assert schema.model_validate_json(request.model_dump_json()) == request
    assert schema.model_json_schema()["additionalProperties"] is False
    assert "user_id" not in schema.model_fields and "root_path" not in schema.model_fields


@pytest.mark.parametrize("schema,payload,entry,kind", INPUTS)
@pytest.mark.parametrize("injected", ["user_id", "root_path", "tools"])
def test_payload_cannot_override_identity_paths_or_tool_policy(schema, payload, entry, kind, injected):
    with pytest.raises(ValidationError) as error:
        schema(**payload, **{injected: "private-injected-value"})
    assert "private-injected-value" not in str(error.value)


@pytest.mark.parametrize("payload", [
    {}, {"patch": "   "}, {"patch": "a", "base": "main"},
    {"repo_id": REPO, "base": "main"}, {"base": "main", "head": "HEAD"},
    {"repo_id": REPO, "base": "--output=secret", "head": "HEAD"},
    {"patch": "界" * (256 * 1024 // 3 + 1)},
])
def test_review_source_exclusivity_and_byte_budget(payload):
    with pytest.raises(ValidationError):
        review.ReviewInput(**payload)


def test_review_revision_mode_and_exact_byte_budget():
    assert review.ReviewInput(repo_id=REPO, base="main", head="HEAD~1").patch is None
    assert review.ReviewInput(patch="a" * (256 * 1024)).patch


@pytest.mark.parametrize("path", ["../auth.py", "app/../auth.py", "/tmp/a.py", "C:/a.py", "app\\a.py", "app//a.py", "app/./a.py", "a\x00.py"])
def test_repository_paths_are_lexically_relative(path):
    with pytest.raises(ValidationError):
        tg.TestGenInput(**{**INPUTS[2][1], "path": path})


@pytest.mark.parametrize("schema,payload", [
    (qa.RepoQAInput, {**INPUTS[1][1], "question": "q" * 4001}),
    (qa.RepoQAInput, {**INPUTS[1][1], "question": "\n "}),
    (tg.TestGenInput, {**INPUTS[2][1], "profile": "arbitrary-shell"}),
    (tg.TestGenInput, {**INPUTS[2][1], "commit": "HEAD"}),
    (bug.BugLocatorInput, {**INPUTS[3][1], "traceback": "界" * (64 * 1024 // 3 + 1)}),
])
def test_bounded_inputs_and_fixed_execution_profile(schema, payload):
    with pytest.raises(ValidationError):
        schema(**payload)


def test_source_location_and_diff_location_are_distinct():
    original = source()
    assert shared.SourceRef.model_validate_json(original.model_dump_json()) == original
    with pytest.raises(ValidationError):
        shared.SourceRef(**{**original.model_dump(), "end_line": 0})
    with pytest.raises(ValidationError):
        shared.SourceRef(**{**original.model_dump(), "commit": "main"})
    with pytest.raises(ValidationError):
        shared.DiffSourceRef(**original.model_dump())


def test_context_is_trusted_frozen_and_observer_is_not_serialized():
    async def observer(event, payload):
        pass
    context = shared.ExecutionContext(user_id=uuid4(), session_id=SESSION, request_id=REPORT, emit=observer)
    assert "emit" not in context.model_dump(mode="json")
    with pytest.raises(ValidationError):
        context.user_id = uuid4()


def test_shared_state_is_grouped_and_keeps_resources_and_identity_out():
    for state in (review.ReviewState, qa.RepoQAState, tg.TestGenState, bug.BugLocatorState):
        hints = get_type_hints(state, include_extras=True)
        assert {"messages", "request_id", "input", "task_type", "status", "result", "warnings", "error"} <= hints.keys()
        assert not {"user_id", "db_session", "client", "vectors", "emit"} & hints.keys()
        assert shared.AgentState.__required_keys__ <= state.__required_keys__


def review_data():
    return review.ReviewResult(dimensions=[review.DimensionResult(dimension=d, status="done", attempts=1, elapsed_ms=1) for d in review.DIMENSIONS],
                               findings=[], files_seen=1, files_reviewed=1, elapsed_ms=2)


def test_review_has_all_dimension_slots_and_cannot_hide_failure_or_skips():
    data = review_data()
    assert review.ReviewResponse(status="done", content="Fixture result", data=data).task_type == "code_review"
    error = shared.AgentError(code="LLM_TIMEOUT", message="Dimension timed out.", retryable=True)
    values = data.model_dump()
    values["dimensions"][0].update(status="failed", error=error.model_dump())
    partial = review.ReviewResult(**values)
    assert review.ReviewResponse(status="partial", content="Fixture result", data=partial).status == "partial"
    with pytest.raises(ValidationError):
        review.ReviewResponse(status="done", content="Fixture result", data=partial)
    with pytest.raises(ValidationError):
        review.ReviewResult(**{**data.model_dump(), "dimensions": [data.dimensions[0]] * 3})
    values["dimensions"] = [{**d, "status": "failed", "error": error.model_dump()} for d in values["dimensions"]]
    with pytest.raises(ValidationError):
        review.ReviewResponse(status="partial", content="Fixture result", data=review.ReviewResult(**values))
    with pytest.raises(ValidationError):
        review.ReviewResponse(status="done", content="Fixture result", data=review.ReviewResult(**{**data.model_dump(), "skipped": [{"file_path": "image.png", "reason": "binary"}]}))


def test_qa_and_bug_outputs_require_versioned_evidence():
    data = qa.QAResult(answer="Fixture answer", sources=[source()], evidence_status="sufficient",
                       retrieval=qa.RetrievalMetadata(commit=COMMIT, candidates=2, reranked=1, top_score=.7, elapsed_ms=1))
    assert qa.RepoQAResponse(status="done", content=data.answer, data=data).data.sources
    with pytest.raises(ValidationError):
        qa.QAResult(**{**data.model_dump(), "sources": []})
    with pytest.raises(ValidationError):
        qa.QAResult(**{**data.model_dump(), "retrieval": {**data.retrieval.model_dump(), "commit": "c" * 40}})
    report = bug.BugReport(commit=COMMIT, commit_source="head", exception={"type": "ValueError", "message": "invalid"},
                           frames=[], candidates=[], evidence_status="insufficient")
    assert bug.BugLocatorResponse(status="partial", content="Insufficient evidence.", data=report).status == "partial"
    with pytest.raises(ValidationError):
        bug.BugLocatorResponse(status="done", content="Insufficient evidence.", data=report)


@pytest.mark.parametrize("execution", [
    {"execution_status": "passed"},
    {"execution_status": "passed", "exit_code": 0, "counts": {"passed": 0, "failed": 0, "errors": 0, "skipped": 5}},
    {"execution_status": "passed", "exit_code": 1, "counts": {"passed": 1, "failed": 1, "errors": 0, "skipped": 0}},
    {"execution_status": "test_failed"},
    {"execution_status": "generated", "exit_code": 0},
])
def test_execution_status_requires_matching_evidence(execution):
    with pytest.raises(ValidationError):
        tg.ExecutionResult(**execution)


def test_test_generation_is_partial_until_execution_passes():
    data = dict(scenarios=[{"category": "normal", "description": "Known fixture", "expected": "Known result"}],
                artifact={"report_id": REPORT, "content_hash": HASH}, execution={"execution_status": "generated"})
    assert tg.TestGenResponse(status="partial", content="Generated only.", data=data).status == "partial"
    with pytest.raises(ValidationError):
        tg.TestGenResponse(status="done", content="Generated only.", data=data)
    data["execution"] = {"execution_status": "passed", "exit_code": 0, "counts": {"passed": 1, "failed": 0, "errors": 0, "skipped": 0}}
    response = tg.TestGenResponse(status="done", content="Schema fixture, not a real run.", data=data)
    assert tg.TestGenResponse.model_validate_json(response.model_dump_json()) == response


@pytest.mark.parametrize("response", [review.ReviewResponse, qa.RepoQAResponse, tg.TestGenResponse, bug.BugLocatorResponse])
def test_failure_is_explicit_and_response_schema_is_serializable(response):
    with pytest.raises(ValidationError):
        response(status="failed", content="Unavailable.")
    result = response(status="failed", content="Unavailable.", error={"code": "AGENT_UNAVAILABLE", "message": "Not implemented."})
    assert result.data is None and result.error.retryable is False
    json.dumps(response.model_json_schema())


def test_imports_are_independent_and_do_not_initialize_models_config_or_orchestrator():
    code = """
import socket,sys
def forbidden(*args,**kwargs):raise AssertionError('Network access during import')
socket.create_connection=socket.getaddrinfo=forbidden
import backend.config as config
config.get_settings=forbidden
config.Settings.__init__=forbidden
from backend.agents.code_review.graph import run_review
from backend.agents.repo_qa.graph import run_repo_qa
from backend.agents.test_gen.graph import run_test_gen
from backend.agents.bug_locator.graph import run_bug_locator
assert not {'backend.core.llm_factory','backend.core.orchestrator','FlagEmbedding','pymilvus','torch'} & sys.modules.keys()
assert not any('EduAgent' in str(getattr(m,'__file__','')) for m in sys.modules.values())
"""
    result = subprocess.run([sys.executable, "-s", "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_contract_stage_does_not_publish_unimplemented_http_routes():
    from backend.main import create_app
    paths = {route.path for route in create_app().routes}
    assert not {"/api/v1/review", "/api/v1/qa", "/api/v1/test-gen", "/api/v1/bug-locator"} & paths
    assert '/api/v1/unified/chat' in paths
