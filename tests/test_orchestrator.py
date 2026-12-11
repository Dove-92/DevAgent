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
    data = {} if status != 'failed' else None
    if task == 'code_review' and data is not None:
        finding = dict(kind='defect', category='boundary', severity='high',
            location=dict(kind='diff', patch_hash='a' * 64, file_path='a.py', side='RIGHT', start_line=1, end_line=1),
            condition='zero input', evidence='return 1 / value', suggestion='reject zero explicitly')
        data = dict(dimensions=[dict(dimension=dimension, status='done', findings=[finding] if dimension == 'defects' else [],
            attempts=1, elapsed_ms=0) for dimension in ('defects', 'security', 'style')],
            findings=[finding], files_seen=1, files_reviewed=1, elapsed_ms=0)
    if task == 'test_gen' and data is not None:
        data = dict(scenarios=[dict(category='boundary', description='finding #1 zero input', expected='explicit rejection')],
            artifact=dict(report_id=str(uuid4()), name='test_generated.py', content_hash='a' * 64),
            execution=dict(execution_status='test_failed' if status == 'partial' else 'passed',
                exit_code=1 if status == 'partial' else 0, counts=dict(passed=2, failed=int(status == 'partial'), errors=0, skipped=0)))
    return AgentResponse(task_type=task, status=status, content=content, data=data, error=error)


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


def workflow_agents(monkeypatch, review_response=None, test_status='done'):
    from backend.agents.code_review.state import ReviewInput
    from backend.agents.test_gen.state import TestGenInput
    calls = []
    def spec(task):
        async def run(value, *, context):
            calls.append((task, value.model_dump(mode='json'), context))
            return review_response if task == 'code_review' and review_response is not None else response(
                task, test_status if task == 'test_gen' else 'done', task + ' complete')
        return (ReviewInput if task == 'code_review' else TestGenInput), run
    monkeypatch.setattr(master, '_agent_spec', spec)
    return calls


def workflow_request(ctx, **test_payload):
    return master.OrchestratorRequest(session_id=ctx.session_id, repo_id=uuid4(), task_type='review_then_test',
        payload={'code_review': {'patch': 'current diff', 'context_commit': 'b' * 40}, 'test_gen': test_payload})


@pytest.mark.asyncio
@pytest.mark.parametrize('test_status,expected', [('done', 'done'), ('partial', 'partial'), ('failed', 'partial')])
async def test_workflow_transfers_actual_findings_records_input_and_preserves_results(monkeypatch, test_status, expected):
    from backend.agents.contracts import historical_messages, upstream_review_messages
    calls = workflow_agents(monkeypatch, test_status=test_status)
    recorded = []
    async def record(task, payload):
        recorded.append((task, payload))
    ctx = context().model_copy(update={'record_task_input': record})
    result = await master.run_orchestrator(workflow_request(ctx), context=ctx)
    assert result.status == expected and [call[0] for call in calls] == ['code_review', 'test_gen']
    payload, child = calls[1][1:]
    assert payload['path'] == 'a.py' and payload['commit'] == 'b' * 40
    assert '本轮Code Review' in payload['expected_behavior']
    source = result.steps[0].response['data']['findings'][0]
    assert child.upstream_review.result['findings'] == [{'index': 1, **source}]
    assert child.upstream_review.reference.report_id == ctx.request_id
    assert child.historical_context is None and not historical_messages(child)
    assert source['evidence'] in upstream_review_messages(child)[0].content
    assert 'upstream_review' not in child.model_dump()
    assert recorded == [('test_gen', payload)]
    assert result.steps[1].input == payload and result.steps[1].finding_indices == [1]
    assert result.steps[1].upstream_reference.report_id == ctx.request_id
    if test_status == 'partial':
        assert result.steps[1].response['data']['execution']['counts']['failed'] == 1
        assert result.steps[1].response['data']['artifact']


@pytest.mark.asyncio
async def test_workflow_without_findings_skips_testgen_and_says_unexecuted(monkeypatch):
    review = response('code_review')
    review.data['findings'] = []
    for dimension in review.data['dimensions']:
        dimension['findings'] = []
    calls = workflow_agents(monkeypatch, review)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx), context=ctx)
    assert result.status == 'done' and [call[0] for call in calls] == ['code_review']
    assert len(result.steps) == 1 and '未生成或执行测试' in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['missing_location', 'invalid_range', 'failed'])
async def test_invalid_or_failed_current_review_never_drives_testgen(monkeypatch, change):
    review = response('code_review', 'failed' if change == 'failed' else 'done')
    if change == 'missing_location':
        del review.data['findings'][0]['location']
    elif change == 'invalid_range':
        review.data['findings'][0]['location']['end_line'] = 0
    calls = workflow_agents(monkeypatch, review)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx), context=ctx)
    assert result.status == 'failed' and [call[0] for call in calls] == ['code_review']
    assert result.error.code == ('CONTROLLED_FAILURE' if change == 'failed' else 'AGENT_EXECUTION_FAILED')


@pytest.mark.asyncio
@pytest.mark.parametrize('path', [None, 'second.py', 'unrelated.py'])
async def test_workflow_multifile_requires_target_and_preserves_original_finding_indices(monkeypatch, path):
    from copy import deepcopy
    review = response('code_review')
    other = deepcopy(review.data['findings'][0])
    other['location']['file_path'] = 'second.py'
    review.data['findings'].append(other)
    calls = workflow_agents(monkeypatch, review)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx, **({'path': path} if path else {})), context=ctx)
    assert result.steps[0].response['data']['findings'] == review.data['findings']
    if path == 'second.py':
        assert result.status == 'done' and result.steps[1].finding_indices == [2]
        assert calls[1][2].upstream_review.result['omitted_findings'] == 1
    else:
        assert result.status == 'partial' and len(calls) == 1
        assert result.error.code == 'WORKFLOW_TARGET_REQUIRED' and '请明确' in result.content


@pytest.mark.asyncio
async def test_workflow_left_side_finding_is_not_mapped_to_new_commit(monkeypatch):
    review = response('code_review')
    review.data['findings'][0]['location']['side'] = 'LEFT'
    calls = workflow_agents(monkeypatch, review)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx), context=ctx)
    assert result.status == 'partial' and result.error.code == 'WORKFLOW_TARGET_REQUIRED' and len(calls) == 1


@pytest.mark.asyncio
async def test_workflow_rejects_conflicting_commits_before_review(monkeypatch):
    calls = workflow_agents(monkeypatch)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx, commit='c' * 40), context=ctx)
    assert result.kind == 'clarification' and not calls


@pytest.mark.asyncio
async def test_auto_workflow_validates_actual_material_and_derives_downstream_fields(monkeypatch):
    calls = workflow_agents(monkeypatch)
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'review_then_test', 'reason': 'review then regression tests',
                    'missing_fields': ['test_gen.path', 'expected_behavior', 'commit']}
    monkeypatch.setattr(master, '_intent_model', Router)
    ctx = context()
    request = workflow_request(ctx).model_copy(update={'task_type': 'auto', 'message': '审查并测试这个Diff'})
    result = await master.run_orchestrator(request, context=ctx)
    assert result.status == 'done' and [call[0] for call in calls] == ['code_review', 'test_gen']
    assert calls[1][1]['path'] == 'a.py' and not result.missing_fields


@pytest.mark.asyncio
async def test_workflow_keeps_full_explicit_behavior_and_rejects_oversized_upstream(monkeypatch):
    calls = workflow_agents(monkeypatch)
    ctx = context()
    explicit = 'x' * 4000
    result = await master.run_orchestrator(workflow_request(ctx, expected_behavior=explicit), context=ctx)
    assert result.status == 'done' and calls[1][1]['expected_behavior'] == explicit
    review = response('code_review')
    review.data['findings'][0]['condition'] = 'x' * 24000
    calls = workflow_agents(monkeypatch, review)
    ctx = context()
    result = await master.run_orchestrator(workflow_request(ctx), context=ctx)
    assert result.status == 'partial' and len(calls) == 1
    assert result.steps[0].response['data']['findings'][0]['condition'] == 'x' * 24000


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
async def test_model_window_does_not_delete_checkpoint_rounds(monkeypatch):
    monkeypatch.setattr(master, "_intent_model", lambda: pytest.fail("model must not run"))
    user, session = uuid4(), uuid4()
    for _ in range(11):
        ctx = ExecutionContext(user_id=user, session_id=session, request_id=uuid4())
        result = await master.run_orchestrator(master.OrchestratorRequest(session_id=session, message="你好"), context=ctx)
        assert result.status == "done"
    config = {"configurable": {"thread_id": master.build_thread_id(str(user), str(session), None)}}
    snapshot = await master.build_orchestrator_graph().aget_state(config)
    assert len(snapshot.values["messages"]) == 22
    assert len(master.history_window(snapshot.values["messages"])) == 12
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


@pytest.mark.asyncio
async def test_dialogue_followups_use_role_ordered_history_and_do_not_rerun_agent(monkeypatch):
    calls, routed, replied = [], [], []
    install_agents(monkeypatch, calls)
    class Router:
        async def ainvoke(self, messages):
            routed.append(messages)
            return {"task_type": "general", "reason": "explain previous finding", "needs_history": True}
    class Reply:
        async def ainvoke(self, messages):
            replied.append(messages)
            return master.AIMessage(content="第一个问题位于 login.py:12。")
    monkeypatch.setattr(master, "_intent_model", Router)
    monkeypatch.setattr(master, "_reply_model", Reply)
    ctx, repo = context(), uuid4()
    await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review", repo_id=repo,
        message="帮我审查登录模块", payload={"patch": "diff"}), context=ctx)
    for question in ("请解释上一句话的含义", "再说明一下"):
        ctx = ctx.model_copy(update={"request_id": uuid4()})
        result = await master.run_orchestrator(master.OrchestratorRequest(
            session_id=ctx.session_id, message=question), context=ctx)
        assert result.status == "done" and not result.agent_executed and not result.steps
        assert result.content == "第一个问题位于 login.py:12。"
    assert len(calls) == 1 and len(routed) == 4 and len(replied) == 2
    # First decision sees only the current request, then history is restored with its roles.
    assert len(routed[0]) == len(routed[2]) == 2
    assert [type(m) for m in replied[0][2:]] == [master.HumanMessage, master.AIMessage, master.HumanMessage]
    assert replied[1][-2].content == "第一个问题位于 login.py:12。"
    config = {"configurable": {"thread_id": master.build_thread_id(str(ctx.user_id), str(ctx.session_id))}}
    saved = (await master.build_orchestrator_graph().aget_state(config)).values
    assert len(saved["messages"]) == 6 and saved["last_task"]["repo_id"] == str(repo)
    assert saved["step_results"] == [] and saved["payload"] == {} and saved["error"] is None


@pytest.mark.asyncio
async def test_independent_question_receives_no_previous_task_or_messages(monkeypatch):
    calls, seen = [], []
    install_agents(monkeypatch, calls)
    class Router:
        async def ainvoke(self, messages):
            seen.append(messages)
            return {"task_type": "general", "reason": "independent Python question", "needs_history": False}
    class Reply:
        async def ainvoke(self, messages):
            seen.append(messages)
            return master.AIMessage(content="装饰器用于包装函数。")
    monkeypatch.setattr(master, "_intent_model", Router)
    monkeypatch.setattr(master, "_reply_model", Reply)
    ctx = context()
    await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review", message="审查登录模块", payload={"patch": "private diff"}), context=ctx)
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="解释一下 Python 装饰器。"), context=ctx)
    assert result.status == "done" and len(calls) == 1 and len(seen) == 2
    assert all(len(messages) == 2 for messages in seen)
    assert all("private diff" not in str(messages) and "审查登录模块" not in str(messages) for messages in seen)


@pytest.mark.asyncio
async def test_history_dependent_rerun_reuses_inputs_only_and_new_task_does_not(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    class Router:
        needs_history = True
        async def ainvoke(self, messages):
            return {"task_type": "code_review", "reason": "review request", "needs_history": self.needs_history}
    model = Router()
    monkeypatch.setattr(master, "_intent_model", lambda: model)
    ctx, repo = context(), uuid4()
    await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review", repo_id=repo, payload={"patch": "old diff"}), context=ctx)
    from tests.test_report_context import attach_history, review_report, install_selection
    stored = review_report(ctx, repo_id=repo, payload={"patch": "old diff"})
    ctx = attach_history(ctx.model_copy(update={"request_id": uuid4()}), [stored])
    install_selection(monkeypatch, stored['report_id'])
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="针对上一个问题重新审查"), context=ctx)
    assert result.agent_executed and calls[-1][1]["patch"] == "old diff"
    assert calls[-1][1]["repo_id"] == str(repo)
    assert "result" not in calls[-1][1] and "history" not in calls[-1][1]
    other_repo = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, repo_id=uuid4(), message="继续审查", payload={}), context=ctx)
    assert not other_repo.agent_executed and len(calls) == 2
    model.needs_history = False
    independent = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="审查另一个登录模块"), context=ctx)
    assert independent.kind == "clarification" and len(calls) == 2


@pytest.mark.asyncio
async def test_same_session_different_users_and_new_sessions_cannot_restore_history(monkeypatch):
    class Router:
        async def ainvoke(self, messages):
            return {"task_type": "general", "reason": "followup", "needs_history": True}
    monkeypatch.setattr(master, "_intent_model", Router)
    monkeypatch.setattr(master, "_reply_model", lambda: pytest.fail("no history may reach reply model"))
    ctx = context()
    await master.run_orchestrator(master.OrchestratorRequest(session_id=ctx.session_id, message="你好"), context=ctx)
    for other in (context(ctx.session_id), ctx.model_copy(update={"session_id": uuid4()})):
        result = await master.run_orchestrator(master.OrchestratorRequest(
            session_id=other.session_id, message="第一个问题是什么"), context=other)
        assert result.kind == "clarification" and result.route_reason == "history_unavailable"


def test_history_window_bounds_complete_pairs_without_mutating_saved_messages():
    messages = []
    for i in range(12):
        messages.extend([master.HumanMessage(content=f"question {i}"), master.AIMessage(content=str(i) * 10000)])
    messages.append(master.HumanMessage(content="unfinished"))
    window = master.history_window(messages)
    assert 2 <= len(window) <= 12 and len(window) % 2 == 0
    assert sum(len(m.content) for m in window) <= 18000
    assert all(len(m.content) <= 6000 for m in window)
    assert window[-2].content == "question 11"
    assert "省略" in window[-1].content
    assert len(messages) == 25 and len(messages[-2].content) == 20000


@pytest.mark.asyncio
@pytest.mark.parametrize(('limit', 'value'), [('MAX_SESSION_MESSAGES', 2), ('MAX_SESSION_CHARS', 1)])
async def test_session_limit_keeps_original_state_and_failed_turn_cannot_replay_old_result(monkeypatch, limit, value):
    monkeypatch.setattr(master, limit, value)
    ctx = context()
    request = master.OrchestratorRequest(session_id=ctx.session_id, message="你好")
    await master.run_orchestrator(request, context=ctx)
    result = await master.run_orchestrator(request, context=ctx)
    assert result.status == "failed" and result.error.code == "SESSION_LIMIT_REACHED"
    config = {"configurable": {"thread_id": master.build_thread_id(str(ctx.user_id), str(ctx.session_id))}}
    snapshot = (await master.build_orchestrator_graph().aget_state(config)).values
    assert len(snapshot["messages"]) == 2


@pytest.mark.asyncio
async def test_reply_failure_is_current_failure_not_last_agent_success(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    class Router:
        async def ainvoke(self, messages):
            return {"task_type": "general", "reason": "explain", "needs_history": True}
    class Reply:
        async def ainvoke(self, messages):
            raise RuntimeError("private reply failure")
    monkeypatch.setattr(master, "_intent_model", Router)
    monkeypatch.setattr(master, "_reply_model", Reply)
    ctx = context()
    await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="code_review", payload={"patch": "diff"}), context=ctx)
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="刚才的问题"), context=ctx)
    assert result.status == "failed" and not result.steps and not result.agent_executed
    assert "private reply failure" not in result.model_dump_json() and "code_review complete" not in result.content


@pytest.mark.asyncio
async def test_pending_task_inputs_survive_clarification_without_becoming_results(monkeypatch):
    calls = []
    install_agents(monkeypatch, calls)
    class Router:
        async def ainvoke(self, messages):
            return {"task_type": "test_gen", "reason": "complete previous task inputs", "needs_history": True}
    monkeypatch.setattr(master, "_intent_model", Router)
    ctx, repo = context(), uuid4()
    pending = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, task_type="test_gen", repo_id=repo,
        payload={"path": "login.py", "expected_behavior": "returns a user"}), context=ctx)
    assert pending.kind == "clarification" and not calls
    completed = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message="补充上一个任务的 Commit，继续生成测试", payload={"commit": "a" * 40}), context=ctx)
    assert completed.status == "done" and completed.agent_executed
    assert calls[0][1]["path"] == "login.py" and calls[0][1]["commit"] == "a" * 40
