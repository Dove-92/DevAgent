"""Real graph/aggregation with controlled model responses, not live LLM evidence."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from openai import AuthenticationError

from backend.agents.code_review import nodes
from backend.agents.code_review.graph import run_review
from backend.agents.code_review.state import ReviewInput, ReviewResponse
from backend.agents.contracts import ExecutionContext
from backend.core.diff_parser import parse_unified_diff
from backend.core.exceptions import MissingConfigError
from scripts import review_diff

PATCH = Path(__file__).resolve().parents[1].joinpath("examples/diffs/sql_injection.diff").read_text(encoding="utf-8")
HASH = parse_unified_diff(PATCH).patch_hash
EVIDENCE = 'return connection.execute(f"SELECT id FROM users WHERE name = \'{username}\'")'


def finding(**updates):
    return {"kind": "defect", "category": "sql_injection", "severity": "high", "location": {"kind": "diff", "patch_hash": HASH,
            "file_path": "app/users.py", "side": "RIGHT", "start_line": 2, "end_line": 2},
            "condition": "Untrusted username contains SQL syntax.", "evidence": EVIDENCE,
            "suggestion": "Use bound parameters.", **updates}


def context(**updates):
    return ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4(), **updates)


@pytest.fixture
def model_setup(monkeypatch):
    calls = []
    async def empty(dimension, messages):
        return {"findings": []}
    handler = SimpleNamespace(call=empty)
    class Model:
        async def ainvoke(self, messages):
            dim = messages[1].content.split("\n", 1)[0].split("：", 1)[1]
            calls.append(dim)
            return await handler.call(dim, messages)
    monkeypatch.setattr(nodes, "get_review_model", lambda: Model())
    monkeypatch.setattr(nodes, "get_settings", lambda: SimpleNamespace(llm_timeout_seconds=1))
    monkeypatch.setattr(nodes, "RETRY_DELAY_SECONDS", 0)
    return handler, calls


@pytest.mark.asyncio
async def test_three_dimensions_really_overlap_and_keep_current_response_contract(model_setup):
    handler, calls = model_setup
    barrier = asyncio.Event()
    active = peak = 0
    async def review(dimension, messages):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 3:
            barrier.set()
        try:
            await asyncio.wait_for(barrier.wait(), .5)
            return {"findings": [finding()] if dimension == "security" else []}
        finally:
            active -= 1
    handler.call = review
    response = await run_review(ReviewInput(patch=PATCH), context=context())
    assert response.status == "done", response.model_dump()
    assert peak == 3 and active == 0
    assert sorted(calls) == ["defects", "security", "style"]
    assert len(response.data.findings) == 1 and response.data.files_reviewed == 1
    assert all(d.attempts == 1 and d.elapsed_ms >= 0 for d in response.data.dimensions)
    assert response.data.elapsed_ms > 0
    assert ReviewResponse.model_validate_json(response.model_dump_json()) == response


@pytest.mark.asyncio
async def test_one_failure_retains_other_dimensions_and_deduplicates_conservatively(model_setup):
    handler, calls = model_setup
    async def review(dimension, messages):
        if dimension == "style":
            raise RuntimeError("private token=do-not-echo")
        return {"findings": [finding(severity="critical"), finding(severity="high"),
                             finding(category="access_control")] if dimension == "security" else []}
    handler.call = review
    result = await run_review(ReviewInput(patch=PATCH), context=context())
    assert result.status == "partial" and len(result.data.dimensions) == 3
    assert len(result.data.findings) == 2 and result.data.findings[0].severity == "critical"
    assert result.data.dimensions[2].status == "failed" and calls.count("style") == 1
    assert "do-not-echo" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_dimension_boundaries_reject_style_security_duplicates(model_setup):
    handler, _ = model_setup
    async def review(dimension, messages):
        return {"findings": [finding()]}
    handler.call = review
    result = await run_review(ReviewInput(patch=PATCH), context=context())
    assert result.status == "partial" and len(result.data.findings) == 1
    assert result.data.findings[0].category == "sql_injection"
    assert any("WRONG_REVIEW_DIMENSION" in w for w in result.warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["hash", "path", "side", "range", "unchanged", "evidence"])
async def test_unverifiable_findings_do_not_erase_valid_findings_or_claim_complete(model_setup, invalid):
    handler, _ = model_setup
    bad = finding()
    bad["location"] = dict(bad["location"])
    if invalid == "hash": bad["location"]["patch_hash"] = "0" * 64
    if invalid == "path": bad["location"]["file_path"] = "unknown.py"
    if invalid == "side": bad["location"]["side"] = "LEFT"
    if invalid == "range": bad["location"]["end_line"] = 1000000000
    if invalid == "unchanged": bad["location"].update(start_line=1, end_line=1)
    if invalid == "evidence": bad["evidence"] = "invented code"
    async def review(dimension, messages):
        return {"findings": [finding(), bad] if dimension == "security" else []}
    handler.call = review
    result = await run_review(ReviewInput(patch=PATCH), context=context())
    assert result.status == "partial" and len(result.data.findings) == 1
    assert result.data.dimensions[1].status == "partial"
    assert result.data.dimensions[1].error.code == "INVALID_FINDING"
    assert any("invalid finding" in warning for warning in result.warnings)


@pytest.mark.asyncio
async def test_output_schema_retry_is_leaf_only(model_setup):
    handler, calls = model_setup
    async def review(dimension, messages):
        if dimension == "security" and calls.count(dimension) == 1:
            return None
        return {"findings": []}
    handler.call = review
    result = await run_review(ReviewInput(patch=PATCH), context=context())
    assert result.status == "done" and calls.count("security") == 2
    assert calls.count("style") == calls.count("defects") == 1
    assert result.data.dimensions[1].attempts == 2


@pytest.mark.asyncio
async def test_timeouts_have_bounded_retries_and_all_failure_is_failure(model_setup, monkeypatch):
    handler, calls = model_setup
    monkeypatch.setattr(nodes, "get_settings", lambda: SimpleNamespace(llm_timeout_seconds=.01))
    async def review(dimension, messages):
        await asyncio.Event().wait()
    handler.call = review
    response = await run_review(ReviewInput(patch=PATCH), context=context())
    assert response.status == "failed" and response.error.code == "LLM_TIMEOUT"
    assert response.data.files_reviewed == 0 and len(calls) == 6
    assert all(d.attempts == 2 and d.status == "failed" for d in response.data.dimensions)


@pytest.mark.asyncio
async def test_authentication_errors_are_not_retried(model_setup):
    handler, calls = model_setup
    async def review(dimension, messages):
        raise AuthenticationError("private-api-key", response=httpx.Response(401, request=httpx.Request("POST", "https://provider.invalid")), body=None)
    handler.call = review
    response = await run_review(ReviewInput(patch=PATCH), context=context())
    assert response.status == "failed" and response.error.code == "LLM_AUTH_FAILED"
    assert len(calls) == 3 and "private-api-key" not in response.model_dump_json()


@pytest.mark.asyncio
async def test_missing_key_is_explicit_and_does_not_attempt_model_requests(model_setup, monkeypatch):
    def unavailable():
        raise MissingConfigError("private-configuration")
    monkeypatch.setattr(nodes, "get_review_model", unavailable)
    result = await run_review(ReviewInput(patch=PATCH), context=context())
    assert result.status == "failed" and result.error.code == "MISSING_CONFIG"
    assert all(d.attempts == 0 for d in result.data.dimensions)
    assert not model_setup[1] and "private-configuration" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_invalid_patch_revision_and_context_stop_before_model(model_setup):
    ctx = context()
    bad = await run_review(ReviewInput(patch="not a diff"), context=ctx)
    revision = await run_review(ReviewInput(repo_id=uuid4(), base="main", head="HEAD"), context=ctx)
    mismatch = await run_review(ReviewInput(patch=PATCH, session_id=uuid4()), context=ctx)
    assert bad.error.code == "FILE_PARSE_FAILED"
    assert revision.error.code == "REPOSITORY_CONTEXT_UNAVAILABLE"
    assert mismatch.error.code == "INVALID_INPUT"
    assert not model_setup[1]


@pytest.mark.asyncio
async def test_binary_only_is_partial_without_calling_model(model_setup):
    patch = "diff --git a/x.png b/x.png\nBinary files a/x.png and b/x.png differ\n"
    result = await run_review(ReviewInput(patch=patch), context=context())
    assert result.status == "partial" and result.data.files_reviewed == 0
    assert result.data.skipped[0].reason == "binary"
    assert not model_setup[1] and all(d.attempts == 0 for d in result.data.dimensions)


@pytest.mark.asyncio
async def test_sensitive_diff_is_never_put_in_model_context(model_setup):
    handler, _ = model_setup
    async def review(dimension, messages):
        assert "secret-material" not in str(messages)
        return {"findings": []}
    handler.call = review
    patch = PATCH + "diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-old\n+secret-material\n"
    result = await run_review(ReviewInput(patch=patch), context=context())
    assert result.status == "partial" and result.data.skipped[0].reason == "sensitive_path"


@pytest.mark.asyncio
async def test_large_numbered_context_is_rejected_without_truncation(model_setup):
    patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1,1000 @@\n" + ("+" + "x" * 60 + "\n") * 1000
    result = await run_review(ReviewInput(patch=patch), context=context())
    assert result.status == "failed" and result.error.code == "INVALID_INPUT"
    assert not model_setup[1]


@pytest.mark.asyncio
async def test_observer_failure_does_not_lose_business_results(model_setup):
    async def broken_observer(event, data):
        raise RuntimeError("private-observer")
    response = await run_review(ReviewInput(patch=PATCH), context=context(emit=broken_observer))
    assert response.status == "done" and any("PROGRESS_OBSERVER_FAILED" in w for w in response.warnings)
    assert "private-observer" not in response.model_dump_json()


@pytest.mark.asyncio
async def test_cancelling_review_cancels_all_dimension_tasks(model_setup):
    handler, _ = model_setup
    entered = asyncio.Event()
    active = 0
    async def review(dimension, messages):
        nonlocal active
        active += 1
        if active == 3: entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1
    handler.call = review
    task = asyncio.create_task(run_review(ReviewInput(patch=PATCH), context=context()))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert active == 0


@pytest.mark.asyncio
async def test_cli_closes_owned_clients(model_setup, monkeypatch):
    closed = []
    async def close(): closed.append(True)
    monkeypatch.setitem(__import__("sys").modules, "backend.core.llm_factory", SimpleNamespace(LLMFactory=SimpleNamespace(aclose=close)))
    result = await review_diff.review_patch(PATCH)
    assert result.status == "done" and closed == [True]
