"""Offline report selection/projection and trusted owner/session callbacks."""
from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from backend.agents.contracts import ExecutionContext, ReportReference
from backend.core import orchestrator as master
from backend.core.reports import ReportStore, selected_report_context
from tests.test_bug_locator import graph_setup as bug_graph_setup
from tests.test_test_gen import graph_setup as testgen_graph_setup
from tests.test_repo_qa import setup as qa_graph_setup


def review_report(context, *, repo_id=None, payload=None, identity=None, topic='登录模块'):
    findings = []
    for index, line in enumerate((4, 12), 1):
        findings.append({'category': f'issue_{index}', 'severity': 'high', 'kind': 'defect',
            'location': {'kind': 'diff', 'patch_hash': 'a' * 64, 'file_path': 'login.py',
                         'start_line': line, 'end_line': line, 'side': 'RIGHT'},
            'condition': f'condition {index}', 'evidence': f'actual_code_{index}()', 'suggestion': f'fix {index}'})
    return {'report_id': str(identity or context.request_id), 'owner': str(context.user_id),
            'session_id': str(context.session_id), 'task_type': 'code_review', 'status': 'done',
            'input': {'task_type': 'code_review', 'message': topic, 'repo_id': str(repo_id) if repo_id else None,
                      'payload': payload or {}},
            'result': {'task_type': 'code_review', 'steps': [{'task_type': 'code_review',
                'response': {'task_type': 'code_review', 'status': 'done', 'content': 'Two stored findings',
                             'data': {'findings': findings}, 'warnings': []}}]}}


def attach_history(context, reports, reads=None):
    async def candidates(task_type):
        items = [{'report_id': row['report_id'], 'task_type': row['task_type'],
                  'message': row['input'].get('message'), 'paths': ['login.py']} for row in reports
                 if row['owner'] == str(context.user_id) and row['session_id'] == str(context.session_id)
                 and (task_type is None or row['task_type'] == task_type)]
        return {'items': items, 'has_more': False}
    async def read(identity):
        if reads is not None:
            reads.append(str(identity))
        row = next((row for row in reports if row['report_id'] == str(identity)
                    and row['owner'] == str(context.user_id) and row['session_id'] == str(context.session_id)
                    and row['report_id'] != str(context.request_id)), None)
        if row is None:
            raise HTTPException(404)
        return deepcopy(row)
    return context.model_copy(update={'report_candidates': candidates, 'read_report': read})


def install_selection(monkeypatch, report_id, *, basis='unique', terms=None, index=None):
    class Selector:
        async def ainvoke(self, messages):
            return {'report_id': report_id, 'task_type': 'code_review', 'finding_index': index,
                    'basis': basis, 'topic_terms': terms or [], 'reason': 'controlled selector'}
    monkeypatch.setattr(master, '_report_model', Selector)


def install_router(monkeypatch):
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'general', 'reason': 'actual report question',
                    'needs_history': True, 'needs_report': True, 'report_task': 'code_review'}
    monkeypatch.setattr(master, '_intent_model', Router)


@pytest.mark.asyncio
async def test_finding_comes_from_report_not_fabricated_dialogue_and_raw_report_is_not_checkpointed(monkeypatch):
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx)
    config = {'configurable': {'thread_id': master.build_thread_id(str(ctx.user_id), str(ctx.session_id))}}
    await master.build_orchestrator_graph().aupdate_state(config, {'messages': [
        master.HumanMessage(content='审查登录'), master.AIMessage(content='猜测位置是 fake.py:999',
            additional_kwargs={'report_id': report['report_id'], 'report_tasks': ['code_review']})]})
    install_router(monkeypatch)
    install_selection(monkeypatch, report['report_id'], basis='dialogue')
    monkeypatch.setattr(master, '_reply_model', lambda: pytest.fail('Exact finding must use stored fields'))
    reads = []
    ctx = attach_history(ctx.model_copy(update={'request_id': uuid4()}), [report], reads)
    before = deepcopy(report)
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='第二个问题具体在哪里？'), context=ctx)
    assert result.status == 'done' and 'login.py:12-12' in result.content and 'actual_code_2' in result.content
    assert 'fake.py' not in result.content and 'actual_code_1' not in result.content
    assert result.history_reference.finding_index == 2 and reads == [report['report_id']]
    assert report == before and not result.agent_executed
    state = (await master.build_orchestrator_graph().aget_state(config)).values
    assert state['history_reference']['report_id'] == report['report_id']
    assert 'actual_code_1' not in str(state) and 'findings_total' not in str(state)


@pytest.mark.asyncio
async def test_multiple_reports_require_grounded_topic_or_dialogue_not_latest(monkeypatch):
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    old = review_report(ctx, identity=uuid4(), topic='登录模块')
    latest = review_report(ctx, identity=uuid4(), topic='支付模块')
    ctx = attach_history(ctx, [latest, old])
    install_router(monkeypatch)
    install_selection(monkeypatch, latest['report_id'], basis='unique')
    request = master.OrchestratorRequest(session_id=ctx.session_id, message='第二个问题在哪里？')
    ambiguous = await master.run_orchestrator(request, context=ctx)
    assert ambiguous.kind == 'clarification' and '无法确定' in ambiguous.content
    install_selection(monkeypatch, old['report_id'], basis='topic', terms=['登录'])
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='登录模块第二个问题在哪里？'), context=ctx)
    assert result.status == 'done' and str(old['report_id']) in result.content
    assert str(latest['report_id']) not in result.content
    install_selection(monkeypatch, latest['report_id'], basis='topic', terms=['登录'])
    wrong_topic = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='登录模块第二个问题在哪里？'), context=ctx)
    assert wrong_topic.kind == 'clarification'


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', ['other_user', 'other_session', 'current_report'])
async def test_explicit_id_cannot_bypass_owner_session_or_current_report(monkeypatch, scope):
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    row_context = ctx.model_copy(update={'user_id': uuid4()}) if scope == 'other_user' else ctx
    if scope == 'other_session':
        row_context = ctx.model_copy(update={'session_id': uuid4()})
    report = review_report(row_context)
    ctx = attach_history(ctx, [report])
    install_router(monkeypatch)
    result = await master.run_orchestrator(master.OrchestratorRequest(session_id=ctx.session_id,
        message=f"报告 {report['report_id']} 第二个问题在哪里？"), context=ctx)
    assert result.kind == 'clarification' and not result.agent_executed
    assert 'actual_code' not in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize('index', [0, 3])
async def test_missing_finding_is_clarification_not_an_invented_location(monkeypatch, index):
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx, identity=uuid4())
    ctx = attach_history(ctx, [report])
    install_router(monkeypatch)
    result = await master.run_orchestrator(master.OrchestratorRequest(session_id=ctx.session_id,
        message=f"报告 {report['report_id']} 第{index}个问题在哪里？"), context=ctx)
    assert result.kind == 'clarification' and 'actual_code' not in result.content


@pytest.mark.asyncio
async def test_store_detail_query_always_filters_user_session_terminal_and_current_id():
    from contextlib import asynccontextmanager
    queries = []
    class Database:
        @asynccontextmanager
        async def session(self):
            yield self
        async def scalar(self, query):
            queries.append(query)
            return None
    user, session, current, target = uuid4(), uuid4(), uuid4(), uuid4()
    with pytest.raises(HTTPException):
        await ReportStore(Database()).get_history(target, user, session, current)
    sql = str(queries[0])
    assert all(part in sql for part in ('reports.user_id =', 'reports.session_id =', 'reports.id !=', 'reports.status !='))
    assert user in queries[0].compile().params.values() and session in queries[0].compile().params.values()


def test_projection_uses_execution_failure_counts_logs_and_keeps_source_unchanged():
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx)
    report['task_type'] = 'test_gen'
    execution = {'execution_status': 'test_failed', 'exit_code': 1,
                 'counts': {'passed': 2, 'failed': 1, 'errors': 0, 'skipped': 0}, 'log_summary': 'assert False == True at test_lock.py:8'}
    report['result'] = {'task_type': 'test_gen', 'steps': [{'task_type': 'test_gen', 'response': {
        'status': 'partial', 'task_type': 'test_gen', 'data': {'execution': execution, 'scenarios': []}}}]}
    before = deepcopy(report)
    context = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='test_gen'))
    assert context.result['execution'] == execution and context.status == 'partial' and report == before
    assert 'read_report' not in ctx.model_dump() and 'historical_context' not in ctx.model_dump()


def test_selected_workflow_step_does_not_inherit_another_steps_error():
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx)
    report['error'] = {'code': 'TEST_FAILED', 'message': 'Later TestGen failed'}
    report['status'] = 'partial'
    report['result']['steps'].append({'task_type': 'test_gen', 'response': {'status': 'failed', 'error': report['error']}})
    selected = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='code_review', finding_index=2))
    assert selected.status == 'done' and selected.result['error'] is None


@pytest.mark.asyncio
async def test_selected_review_finding_becomes_testgen_input_and_separate_runtime_context(monkeypatch):
    from tests.test_orchestrator import install_agents
    calls = []
    install_agents(monkeypatch, calls)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    repo = uuid4()
    report = review_report(ctx, identity=uuid4(), repo_id=repo, payload={'patch': 'private diff', 'context_commit': 'a' * 40})
    ctx = attach_history(ctx, [report])
    recorded = []
    async def record_input(task, payload):
        recorded.append((task, deepcopy(payload)))
    ctx = ctx.model_copy(update={'record_task_input': record_input})
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'test_gen', 'reason': 'regression for finding', 'needs_history': True,
                    'needs_report': True, 'report_task': 'code_review',
                    'missing_fields': ['test_gen.repo_id', 'test_gen.commit', 'test_gen.path']}
    monkeypatch.setattr(master, '_intent_model', Router)
    install_selection(monkeypatch, report['report_id'])
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='针对第二个问题生成测试'), context=ctx)
    assert result.status == 'done' and result.agent_executed and len(calls) == 1
    task, payload, agent_context = calls[0]
    assert task == 'test_gen' and payload['path'] == 'login.py' and payload['commit'] == 'a' * 40
    assert payload['repo_id'] == str(repo) and 'fix 2' in payload['expected_behavior']
    assert 'fix 1' not in payload['expected_behavior'] and 'historical_context' not in payload and 'patch' not in payload
    historical = agent_context.historical_context
    assert historical.reference.finding_index == 2 and historical.result['findings'][0]['evidence'] == 'actual_code_2()'
    assert len(historical.result['findings']) == 1 and 'private diff' not in historical.model_dump_json()
    assert result.steps[0].input['path'] == 'login.py'
    assert result.history_reference.report_id == UUID(report['report_id'])
    assert recorded == [('test_gen', payload)]


@pytest.mark.asyncio
async def test_prepare_current_report_keeps_original_submission_and_checks_repo_owner():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    user, session, current, repo = uuid4(), uuid4(), uuid4(), uuid4()
    original = {'task_type': 'auto', 'message': '针对第二个问题生成测试', 'payload': {'commit': 'a' * 40}}
    row = SimpleNamespace(input=deepcopy(original), repo_id=None)
    queries = []
    class Database:
        @asynccontextmanager
        async def session(self):
            yield self
        async def scalar(self, query):
            queries.append(query)
            return row if len(queries) == 1 else repo
    payload = {'repo_id': str(repo), 'session_id': str(session), 'path': 'login.py', 'commit': 'a' * 40}
    await ReportStore(Database()).prepare_agent_input(current, user, session, 'test_gen', payload)
    assert row.repo_id == repo and row.input['payload'] == payload and row.input['submitted'] == original
    assert all(part in str(queries[0]) for part in ('reports.id =', 'reports.user_id =', 'reports.session_id =', 'reports.status =', 'FOR UPDATE'))
    assert 'repositories.owner_id =' in str(queries[1])


@pytest.mark.asyncio
async def test_workflow_resolved_test_input_preserves_review_and_submitted_request():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from backend.db.models import Report
    user, session, current, repo = uuid4(), uuid4(), uuid4(), uuid4()
    original = {'task_type': 'review_then_test', 'payload': {'code_review': {'patch': 'actual diff'}, 'test_gen': {}}}
    row = SimpleNamespace(input=deepcopy(original), repo_id=repo)
    class Database:
        @asynccontextmanager
        async def session(self):
            yield self
        async def scalar(self, query):
            return row if query.column_descriptions[0]['entity'] is Report else repo
    payload = {'repo_id': str(repo), 'session_id': str(session), 'path': 'a.py', 'commit': 'a' * 40}
    store = ReportStore(Database())
    await store.prepare_agent_input(current, user, session, 'test_gen', payload)
    assert row.input['submitted'] == original
    assert row.input['payload'] == {'code_review': original['payload']['code_review'], 'test_gen': payload}
    with pytest.raises(Exception):
        await store.prepare_agent_input(current, user, session, 'code_review', payload)


@pytest.mark.asyncio
async def test_diff_only_report_missing_repo_commit_clarifies_without_guessing_head(monkeypatch):
    from tests.test_orchestrator import install_agents
    calls = []
    install_agents(monkeypatch, calls)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx, identity=uuid4())
    ctx = attach_history(ctx, [report])
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'test_gen', 'reason': 'regression', 'needs_history': True,
                    'needs_report': True, 'report_task': 'code_review'}
    monkeypatch.setattr(master, '_intent_model', Router)
    install_selection(monkeypatch, report['report_id'])
    result = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='针对第二个问题生成测试'), context=ctx)
    assert result.kind == 'clarification' and not calls
    assert {'test_gen.repo_id', 'test_gen.commit'} <= set(result.missing_fields)


@pytest.mark.asyncio
async def test_supplementing_pending_cross_agent_task_reloads_the_same_report_and_finding(monkeypatch):
    from tests.test_orchestrator import install_agents
    calls, reads = [], []
    install_agents(monkeypatch, calls)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx, identity=uuid4(), repo_id=uuid4(), payload={'patch': 'diff'})
    ctx = attach_history(ctx, [report], reads)
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'test_gen', 'reason': 'continue regression', 'needs_history': True,
                    'needs_report': True, 'report_task': 'code_review'}
    monkeypatch.setattr(master, '_intent_model', Router)
    install_selection(monkeypatch, report['report_id'])
    pending = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='针对第二个问题生成测试'), context=ctx)
    assert pending.kind == 'clarification' and 'test_gen.commit' in pending.missing_fields and not calls
    completed = await master.run_orchestrator(master.OrchestratorRequest(
        session_id=ctx.session_id, message='补充Commit，继续生成测试', payload={'commit': 'c' * 40}), context=ctx)
    assert completed.status == 'done' and len(calls) == 1
    assert calls[0][2].historical_context.reference.finding_index == 2
    assert calls[0][1]['commit'] == 'c' * 40 and calls[0][1]['path'] == 'login.py'
    assert all(identity == report['report_id'] for identity in reads)


@pytest.mark.asyncio
async def test_history_inputs_do_not_discard_untrusted_session_or_override_current_qa_question(monkeypatch):
    from tests.test_orchestrator import install_agents
    calls = []
    install_agents(monkeypatch, calls)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx, identity=uuid4(), payload={'patch': 'old diff'})
    ctx = attach_history(ctx, [report])
    class Router:
        async def ainvoke(self, messages):
            return {'task_type': 'code_review', 'reason': 'rerun', 'needs_history': True,
                    'needs_report': True, 'report_task': 'code_review'}
    monkeypatch.setattr(master, '_intent_model', Router)
    result = await master.run_orchestrator(master.OrchestratorRequest(session_id=ctx.session_id,
        message=f"重新审查报告 {report['report_id']}", payload={'session_id': str(uuid4())}), context=ctx)
    assert result.kind == 'clarification' and not calls
    historical = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='code_review'))
    historical.reference.task_type = 'repo_qa'
    state = {'repo_id': None, 'payload': {'question': 'current explicit question'}}
    prepared = master._history_task_input(state, 'repo_qa', historical, {'question': 'old question', 'repo_id': str(uuid4())})
    assert prepared['payload']['question'] == 'current explicit question'


@pytest.mark.asyncio
async def test_fixed_workflow_uses_current_review_and_does_not_receive_history(monkeypatch):
    from tests.test_orchestrator import install_agents
    calls = []
    install_agents(monkeypatch, calls)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(ctx, identity=uuid4())
    historical = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='code_review'))
    ctx = ctx.model_copy(update={'historical_context': historical})
    result = await master.run_orchestrator(master.OrchestratorRequest(session_id=ctx.session_id,
        task_type='review_then_test', repo_id=uuid4(), payload={'code_review': {'patch': 'fresh diff'},
        'test_gen': {'path': 'a.py', 'commit': 'b' * 40, 'expected_behavior': 'fresh contract'}}), context=ctx)
    assert result.status == 'done' and [call[0] for call in calls] == ['code_review', 'test_gen']
    assert all(call[2].historical_context is None for call in calls)
    assert calls[1][1]['expected_behavior'] == 'fresh contract'
    assert calls[1][2].upstream_review.reference.report_id == ctx.request_id
    assert result.steps[0].input['patch'] == 'fresh diff'


def with_reference(context):
    report = review_report(context, identity=uuid4())
    historical = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='code_review', finding_index=2))
    return context.model_copy(update={'historical_context': historical})


def assert_selected_reference(messages):
    references = [message.content for message in messages if '历史任务参考资料' in str(message.content)]
    assert len(references) == 1 and 'actual_code_2' in references[0] and 'actual_code_1' not in references[0]
    assert messages[-1].content != references[0]


@pytest.mark.asyncio
async def test_review_graph_passes_selected_reference_to_each_dimension(monkeypatch):
    from types import SimpleNamespace
    from backend.agents.code_review import nodes
    from backend.agents.code_review.graph import run_review
    from backend.agents.code_review.state import ReviewInput
    from tests.test_code_review import PATCH
    seen = []
    class Model:
        async def ainvoke(self, messages):
            seen.append(messages)
            return {'findings': []}
    monkeypatch.setattr(nodes, 'get_review_model', Model)
    monkeypatch.setattr(nodes, 'get_settings', lambda: SimpleNamespace(llm_timeout_seconds=1))
    context = with_reference(ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4()))
    result = await run_review(ReviewInput(patch=PATCH), context=context)
    assert result.status == 'done' and len(seen) == 3
    for messages in seen:
        assert_selected_reference(messages)


@pytest.mark.asyncio
async def test_testgen_graph_passes_selected_reference_to_generation(monkeypatch, testgen_graph_setup):
    from backend.agents.test_gen import nodes
    from backend.agents.test_gen.graph import run_test_gen
    request, context, reply, called = testgen_graph_setup
    seen = []
    class Model:
        async def ainvoke(self, messages):
            seen.append(messages)
            return reply.value
    monkeypatch.setattr(nodes, 'get_test_model', Model)
    result = await run_test_gen(request, context=with_reference(context))
    assert result.status == 'done' and called == ['docker'] and len(seen) == 1
    assert_selected_reference(seen[0])


@pytest.mark.asyncio
@pytest.mark.parametrize('matches', [True, False])
async def test_testgen_graph_uses_current_upstream_and_rejects_mismatched_source(monkeypatch, testgen_graph_setup, matches):
    from backend.agents.test_gen import nodes
    from backend.agents.test_gen.graph import run_test_gen
    request, context, reply, called = testgen_graph_setup
    report = review_report(context)
    finding = report['result']['steps'][0]['response']['data']['findings'][0]
    finding['location'].update(file_path='sample.py', start_line=4, end_line=4)
    finding['evidence'] = 'def f(x): return x' if matches else 'def f(x): return old()'
    upstream = selected_report_context(report, ReportReference(report_id=context.request_id, task_type='code_review', finding_index=1))
    seen = []
    class Model:
        async def ainvoke(self, messages):
            seen.extend(messages)
            return reply.value
    monkeypatch.setattr(nodes, 'get_test_model', Model)
    result = await run_test_gen(request, context=context.model_copy(update={'upstream_review': upstream}))
    if matches:
        assert result.status == 'done' and called == ['docker']
        message = next(item.content for item in seen if '本轮组合任务的上游Code Review实际结果' in item.content)
        assert finding['evidence'] in message and str(context.request_id) in message
        assert not any('历史任务参考资料' in item.content for item in seen)
    else:
        assert result.status == 'failed' and result.error.code == 'UPSTREAM_SOURCE_MISMATCH'
        assert not seen and not called


@pytest.mark.asyncio
@pytest.mark.parametrize('matches', [True, False])
async def test_testgen_narrows_history_focus_only_when_current_source_matches_finding(monkeypatch, matches):
    from types import SimpleNamespace
    from backend.agents.test_gen import nodes
    from backend.core import test_context
    context = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    report = review_report(context, identity=uuid4())
    source = 'class Login:\n    def authenticate(self, value):\n        return value != "secret"\n'
    finding = report['result']['steps'][0]['response']['data']['findings'][1]
    finding['location'].update(start_line=3, end_line=3)
    finding['evidence'] = '        return value != "secret"' if matches else 'return outdated()'
    historical = selected_report_context(report, ReportReference(report_id=report['report_id'], task_type='code_review', finding_index=2))
    context = context.model_copy(update={'historical_context': historical})
    target = test_context.parse_target('login.py', source)
    monkeypatch.setattr(test_context, 'load_target', lambda *args: deepcopy(target))
    state = {'input': {'repo_id': str(uuid4()), 'commit': 'a' * 40, 'path': 'login.py', 'expected_behavior': 'reject wrong password'}}
    loaded = await nodes.load_target_node(state, SimpleNamespace(context=context))
    assert loaded['target_source']['symbol'] == ('Login.authenticate' if matches else None)
    assert loaded['target_source']['source'] == source and target['symbol'] is None


@pytest.mark.asyncio
async def test_qa_graph_uses_history_target_for_retrieval_and_separate_generation_context(monkeypatch, qa_graph_setup):
    from backend.agents.repo_qa import nodes
    from backend.agents.repo_qa.graph import run_repo_qa
    from tests.test_repo_qa import context, request
    prepared, calls, _, _ = qa_graph_setup
    queries = []
    def prepare(value, context):
        queries.append(value.question)
        return deepcopy(prepared)
    monkeypatch.setattr(nodes, 'prepare_retrieval', prepare)
    result = await run_repo_qa(request(), context=with_reference(context()))
    assert result.status == 'done' and 'login.py' in queries[0]
    assert_selected_reference(calls[0])


@pytest.mark.asyncio
async def test_bug_graph_passes_selected_reference_but_keeps_fresh_evidence_contract(bug_graph_setup):
    from backend.agents.bug_locator.graph import run_bug_locator
    from tests.test_bug_locator import CHUNK
    request, context, _, _, calls = bug_graph_setup
    result = await run_bug_locator(request, context=with_reference(context))
    assert result.status == 'done' and result.data.candidates[0].location == CHUNK.source
    assert_selected_reference(calls[0])
