"""Lightweight master-flow tests; professional Agents and models are substituted."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.agents.contracts import AgentError, AgentResponse, ExecutionContext
from backend.core import orchestrator as master


def context(session=None):
    return ExecutionContext(user_id=uuid4(), session_id=session or uuid4(), request_id=uuid4())


def response(task, status="done", content="ok"):
    error = AgentError(code="CONTROLLED_FAILURE", message="Controlled failure.") if status == "failed" else None
    return AgentResponse(task_type=task, status=status, content=content, data={} if status != "failed" else None, error=error)


def install_agents(monkeypatch, calls, statuses=None):
    statuses = statuses or {}

    class ReviewInput(master.ContractModel):
        repo_id: str | None = None
        session_id: str
        patch: str

    class QAInput(master.ContractModel):
        repo_id: str
        session_id: str
        question: str

    class TestInput(master.ContractModel):
        repo_id: str
        session_id: str
        commit: str
        path: str
        expected_behavior: str

    class BugInput(master.ContractModel):
        repo_id: str
        session_id: str
        traceback: str

    inputs = {"code_review": ReviewInput, "repo_qa": QAInput, "test_gen": TestInput, "bug_locator": BugInput}

    def spec(task):
        async def run(value, *, context):
            calls.append((task, value.model_dump(), context))
            return response(task, statuses.get(task, "done"), task + " complete")
        return inputs[task], run

    monkeypatch.setattr(master, "_agent_spec", spec)


@pytest.mark.asyncio
async def test_explicit_single_agent_bypasses_intent_and_passes_trusted_context(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    monkeypatch.setattr(master, "_intent_model", lambda: pytest.fail("intent model must not run"))
    ctx = context()
    request = master.OrchestratorRequest(session_id=ctx.session_id, task_type="code_review", payload={"patch": "diff"})
    result = await master.run_orchestrator(request, context=ctx)
    assert result.status == "done" and result.kind == "agent" and result.plan == ["code_review"]
    assert calls[0][0] == "code_review" and calls[0][1]["session_id"] == str(ctx.session_id)
    assert calls[0][2] is ctx


@pytest.mark.asyncio
async def test_all_four_explicit_routes_use_their_existing_adapter(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    repo = str(uuid4())
    payloads = {
        "code_review": {"patch": "diff"},
        "repo_qa": {"repo_id": repo, "question": "where"},
        "test_gen": {"repo_id": repo, "commit": "a" * 40, "path": "a.py", "expected_behavior": "returns one"},
        "bug_locator": {"repo_id": repo, "traceback": "ValueError: bad"},
    }
    for task, payload in payloads.items():
        ctx = context()
        result = await master.run_orchestrator(master.OrchestratorRequest(
            session_id=ctx.session_id, task_type=task, payload=payload,
        ), context=ctx)
        assert result.status == "done" and result.steps[0].task_type == task
    assert [item[0] for item in calls] == list(payloads)


@pytest.mark.asyncio
async def test_auto_route_uses_one_structured_decision_and_message_as_question(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    routed = []

    class Model:
        async def ainvoke(self, messages):
            routed.append(messages)
            return {"task_type": "repo_qa", "reason": "repository question", "missing_fields": []}

    monkeypatch.setattr(master, "_intent_model", Model)
    ctx, repo = context(), uuid4()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="auto", repo_id=repo, message="How is signing implemented?",
    ), context=ctx)
    assert result.status == "done" and len(routed) == 1
    assert calls[0][1]["question"] == "How is signing implemented?" and calls[0][1]["repo_id"] == str(repo)


@pytest.mark.asyncio
async def test_intent_failure_never_defaults_to_an_agent(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)

    class Model:
        async def ainvoke(self, messages):
            raise RuntimeError("private-router-detail")

    monkeypatch.setattr(master, "_intent_model", Model)
    ctx = context()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="Please handle this request.",
    ), context=ctx)
    assert result.status == "failed" and result.error.code == "ROUTING_FAILED"
    assert "private-router" not in result.model_dump_json() and not calls


@pytest.mark.asyncio
async def test_missing_inputs_clarify_without_running_agent(monkeypatch):
    ctx = context()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="test_gen", payload={},
    ), context=ctx)
    assert result.status == "partial" and result.kind == "clarification" and not result.agent_executed
    assert {"test_gen.repo_id", "test_gen.commit", "test_gen.path", "test_gen.expected_behavior"} <= set(result.missing_fields)


@pytest.mark.asyncio
async def test_fixed_workflow_runs_review_then_test_and_aggregates(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls, {"code_review": "partial"})
    ctx, repo = context(), uuid4()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="review_then_test", repo_id=repo,
        payload={"code_review": {"patch": "diff"}, "test_gen": {
            "commit": "a" * 40, "path": "a.py", "expected_behavior": "returns one",
        }},
    ), context=ctx)
    assert [item[0] for item in calls] == ["code_review", "test_gen"]
    assert result.status == "partial" and result.kind == "workflow"
    assert [step.task_type for step in result.steps] == ["code_review", "test_gen"]


@pytest.mark.asyncio
async def test_failed_first_workflow_step_stops_following_agent(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls, {"code_review": "failed"})
    ctx, repo = context(), uuid4()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="review_then_test", repo_id=repo,
        payload={"code_review": {"patch": "diff"}, "test_gen": {
            "commit": "a" * 40, "path": "a.py", "expected_behavior": "returns one",
        }},
    ), context=ctx)
    assert [item[0] for item in calls] == ["code_review"]
    assert result.status == "failed" and result.error.code == "CONTROLLED_FAILURE"


@pytest.mark.asyncio
async def test_failed_second_step_keeps_completed_review(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls, {"test_gen": "failed"})
    ctx, repo = context(), uuid4()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="review_then_test", repo_id=repo,
        payload={"code_review": {"patch": "diff"}, "test_gen": {
            "commit": "a" * 40, "path": "a.py", "expected_behavior": "returns one",
        }},
    ), context=ctx)
    assert [step.status for step in result.steps] == ["done", "failed"]
    assert result.status == "partial" and result.steps[0].response["content"] == "code_review complete"


@pytest.mark.asyncio
async def test_agent_exception_is_sanitized(monkeypatch):
    class Input(master.ContractModel):
        session_id: str

    async def broken(*args, **kwargs):
        raise RuntimeError("private-provider-detail")

    monkeypatch.setattr(master, "_agent_spec", lambda task: (Input, broken))
    ctx = context()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review",
    ), context=ctx)
    assert result.status == "failed" and result.error.code == "AGENT_EXECUTION_FAILED"
    assert "private-provider" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_general_rule_uses_no_model_or_agent(monkeypatch):
    monkeypatch.setattr(master, "_intent_model", lambda: pytest.fail("model must not run"))
    monkeypatch.setattr(master, "_agent_spec", lambda task: pytest.fail("agent must not run"))
    ctx = context()
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="你好",
    ), context=ctx)
    assert result.status == "done" and result.kind == "general" and not result.agent_executed


@pytest.mark.asyncio
async def test_memory_keeps_ten_complete_rounds(monkeypatch):
    monkeypatch.setattr(master, "_intent_model", lambda: pytest.fail("model must not run"))
    user, session = uuid4(), uuid4()
    for _ in range(11):
        ctx = ExecutionContext(user_id=user, session_id=session, request_id=uuid4())
        result = await master.run_orchestrator(master.OrchestratorRequest(session_id=session, message="你好"), context=ctx)
        assert result.status == "done"
    config = {"configurable": {"thread_id": master.build_thread_id(str(user), str(session), None)}}
    snapshot = await master.build_orchestrator_graph().aget_state(config)
    assert len(snapshot.values["messages"]) == 20
    assert isinstance(snapshot.values["messages"][0], master.HumanMessage)


@pytest.mark.asyncio
async def test_session_and_repository_mismatches_fail_before_agents(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    ctx = context()
    wrong_session = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=uuid4(), task_type="code_review", payload={"patch": "diff"},
    ), context=ctx)
    wrong_repo = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review", repo_id=uuid4(),
        payload={"repo_id": str(uuid4()), "patch": "diff"},
    ), context=ctx)
    auto_workflow_repo_mismatch = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="auto", message="review and test",
        payload={"code_review": {"repo_id": str(uuid4()), "patch": "diff"},
                 "test_gen": {"repo_id": str(uuid4())}},
    ), context=ctx)
    assert wrong_session.error.code == wrong_repo.error.code == auto_workflow_repo_mismatch.error.code == "INVALID_INPUT"
    assert not calls
