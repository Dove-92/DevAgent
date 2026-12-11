"""Opt-in real PG/model/Agent/MCP/Docker acceptance using an existing owned report."""
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text

from backend.agents.contracts import ExecutionContext
from backend.config import PROJECT_ROOT, get_settings
from backend.core import orchestrator as master
from backend.core.auth import create_access_token
from backend.core.llm_factory import LLMFactory
from backend.core.reports import ReportStore
from backend.db.models import Report, Repository, User
from backend.db.session import Database
from backend.main import create_app

pytestmark = pytest.mark.integration


async def cold_probe(user, session, destination):
    """A separate interpreter has no dialogue; ambiguous real reports must clarify."""
    database = Database(get_settings())
    store = ReportStore(database)
    current = uuid4()
    async def candidates(task):
        return await store.history_candidates(UUID(user), UUID(session), current, task)
    async def read(identity):
        return await store.get_history(identity, UUID(user), UUID(session), current)
    try:
        context = ExecutionContext(user_id=user, session_id=session, request_id=current,
                                   report_candidates=candidates, read_report=read)
        config = {'configurable': {'thread_id': master.build_thread_id(user, session)}}
        assert not (await master.build_orchestrator_graph().aget_state(config)).values
        result = await master.run_orchestrator(master.OrchestratorRequest(
            session_id=session, message='第二个问题具体在哪里？'), context=context)
        Path(destination).write_text(result.model_dump_json(indent=2), encoding='utf-8')
        assert result.kind == 'clarification' and result.route_reason == 'report_reference_required', result
    finally:
        await database.aclose()
        await LLMFactory.aclose()


@pytest.mark.asyncio
async def test_real_stored_review_to_testgen_and_failed_test_followup(monkeypatch):
    settings = get_settings()
    if not settings.llm_configured:
        pytest.skip('Real model is not configured')
    run_dir = PROJECT_ROOT / 'logs' / ('report_context_live_' + uuid4().hex)
    run_dir.mkdir(parents=True)
    record = {'status': 'running', 'transport': 'real ASGI HTTP/JWT + PG + DeepSeek + TCP MCP + Docker',
              'model_calls': [], 'rounds': [], 'cases': {}}
    # Record actual models without replacing any output or Agent/tool execution.
    class RecordingModel:
        def __init__(self, model, role):
            self.model, self.role = model, role
        async def ainvoke(self, messages):
            call = {'role': self.role, 'messages': [message.model_dump(mode='json') for message in messages]}
            record['model_calls'].append(call)
            output = await self.model.ainvoke(messages)
            call['output'] = output.model_dump(mode='json') if hasattr(output, 'model_dump') else output
            return output
    from backend.agents.test_gen import nodes as test_nodes
    from backend.agents.code_review import nodes as review_nodes
    for module, name, role in [(master, '_intent_model', 'route'), (master, '_report_model', 'selection'),
                               (master, '_reply_model', 'reply'), (test_nodes, 'get_test_model', 'test_gen'),
                               (review_nodes, 'get_review_model', 'code_review')]:
        original = getattr(module, name)
        monkeypatch.setattr(module, name, lambda original=original, role=role: RecordingModel(original(), role))
    database = Database(settings)
    app = create_app(settings)
    try:
        async with database.session() as db:
            assert await db.scalar(text("SELECT count(*) FROM reports WHERE status='processing'")) == 0
            user = await db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.created_at))
            assert user is not None
            # Find an existing executed Review with at least two findings, not synthesized report JSON.
            candidates = (await db.scalars(select(Report).where(Report.user_id == user.id,
                Report.status.in_(['done', 'partial'])).order_by(Report.created_at))).all()
            source = next((row for row in candidates if any(len((step.get('response', {}).get('data') or {}).get('findings', [])) >= 2
                          for step in (row.result or {}).get('steps', []) if step.get('task_type') == 'code_review')), None)
            assert source is not None, 'A real owned Review report with two findings is required'
            user_id, session, source_id = user.id, source.session_id, source.id
            repository = await db.get(Repository, source.repo_id)
            assert repository is not None and repository.owner_id == user_id
            baseline = dict((await db.execute(text("SELECT id::text,md5(input::text || coalesce(result::text,'') || status) FROM reports"))).all())
        from backend.core.repo_access import GitRepository
        commit = GitRepository(Path(repository.root_path), settings.repo_allowed_roots).clean_head()
        store = ReportStore(database)
        source_report = await store.get_history(source_id, user_id, session, uuid4())
        finding = next(step for step in source_report['result']['steps'] if step['task_type'] == 'code_review')['response']['data']['findings'][1]
        record.update(source_report=source_report, fixed_commit=commit, session_id=str(session))
        headers = {'Authorization': 'Bearer ' + create_access_token(user_id, settings)}
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://acceptance', headers=headers) as client:
                async def ask(question, payload=None, task='auto'):
                    started = perf_counter()
                    body = {'session_id': str(session), 'task_type': task, 'message': question, 'payload': payload or {}}
                    accepted = await client.post('/api/v1/unified/chat', json=body)
                    assert accepted.status_code == 202, accepted.text
                    report_id = accepted.json()['report_id']
                    item = {'input': body, 'report_id': report_id}
                    record['rounds'].append(item)
                    service = app.state.report_service
                    if service.tasks:
                        await asyncio.wait_for(asyncio.gather(*list(service.tasks)), timeout=300)
                    response = await client.get('/api/v1/reports/' + report_id)
                    assert response.status_code == 200
                    report = response.json()
                    item.update(seconds=round(perf_counter() - started, 3), report=report)
                    return report
                located = await ask(f'报告 {source_id} 第二个问题具体在哪里？')
                assert located['status'] == 'done' and finding['location']['file_path'] in located['result']['content']
                assert finding['evidence'] in located['result']['content'] and not located['result']['agent_executed']
                record['cases']['stored_finding'] = 'passed'
                generated = await ask(f'针对报告 {source_id} 第二个问题生成测试。', {'commit': commit})
                record['test_report_id'] = generated['report_id']
                result = generated['result']
                assert result['agent_executed'] and result['steps'][0]['task_type'] == 'test_gen', result
                execution = result['steps'][0]['response']['data']['execution']
                assert execution['execution_status'] in ('passed', 'test_failed'), execution
                calls = [call for call in record['model_calls'] if call['role'] == 'test_gen']
                assert calls and str(source_id) in json.dumps(calls[-1]['messages'], ensure_ascii=False)
                reference_message = next(message['content'] for message in calls[-1]['messages'] if '历史任务参考资料' in message['content'])
                received = json.loads(reference_message.split('\n', 2)[1])
                assert received['result']['findings'][0]['evidence'] == finding['evidence']
                assert result['steps'][0]['input']['path'] == finding['location']['file_path']
                record['cases']['cross_agent_real_execution'] = 'passed'
                failed_report_id = generated['report_id']
                failure_execution = execution
                question = '刚才生成的测试为什么失败？'
                if execution['execution_status'] == 'passed':
                    assert execution['exit_code'] == 0 and execution['counts']['passed'] > 0
                    assert not execution['counts']['failed'] and not execution['counts']['errors']
                    corrected = await ask('刚才生成的测试为什么失败？')
                    assert corrected['status'] == 'done' and not corrected['result']['agent_executed']
                    assert corrected['result']['history_reference']['report_id'] == generated['report_id']
                    assert any(word in corrected['result']['content'] for word in ('通过', 'passed', '没有失败', '未失败'))
                    record['cases']['passed_result_does_not_invent_failure'] = 'passed'
                    async with database.session() as db:
                        failed = await db.scalar(select(Report).where(Report.user_id == user_id,
                            Report.session_id == session, Report.status != 'processing',
                            Report.result['steps'][0]['response']['data']['execution']['execution_status'].astext == 'test_failed'
                            ).order_by(Report.created_at.desc()).limit(1))
                    assert failed is not None, 'A real failed TestGen Report is required; never fabricate one'
                    failed_report_id = str(failed.id)
                    failure_execution = failed.result['steps'][0]['response']['data']['execution']
                    question = f'报告 {failed_report_id} 的测试为什么失败？'
                assert failure_execution['exit_code'] == 1 and failure_execution['counts']['failed'] + failure_execution['counts']['errors'] > 0
                explained = await ask(question)
                assert explained['status'] == 'done' and not explained['result']['agent_executed']
                assert explained['result']['history_reference']['report_id'] == failed_report_id
                reply_calls = [call for call in record['model_calls'] if call['role'] == 'reply']
                reference_message = next(message['content'] for message in reply_calls[-1]['messages']
                                         if message['content'].startswith('以下是按当前用户和会话从数据库读取'))
                received = json.loads(reference_message.split('\n', 1)[1])
                assert received['result']['execution']['log_summary'] == failure_execution['log_summary']
                record['failure_analysis_report_id'] = failed_report_id
                record['cases']['actual_test_failure_analysis'] = 'passed'
                patch = (PROJECT_ROOT / 'examples/diffs/sql_injection.diff').read_text(encoding='utf-8').replace('app/users.py', 'payments.py')
                later = await ask('审查支付模块这个独立Diff', {'patch': patch}, task='code_review')
                assert later['status'] == 'done' and later['result']['agent_executed']
                old_topic = await ask(f"{finding['location']['file_path']} 的旧审查报告中，第二个问题在哪里？")
                assert old_topic['status'] == 'done'
                assert old_topic['result']['history_reference']['report_id'] == str(source_id)
                assert old_topic['result']['history_reference']['report_id'] != later['report_id']
                record['cases']['not_latest_report'] = 'passed'
                other = {'Authorization': 'Bearer ' + create_access_token(uuid4(), settings)}
                assert (await client.get('/api/v1/reports/' + str(source_id), headers=other)).status_code == 401
                from fastapi import HTTPException
                for other_user, other_session in [(uuid4(), session), (user_id, uuid4())]:
                    with pytest.raises(HTTPException) as denied:
                        await store.get_history(source_id, other_user, other_session, uuid4())
                    assert denied.value.status_code == 404
                    assert not (await store.history_candidates(other_user, other_session, uuid4(), 'code_review'))['items']
                record['cases']['real_owner_and_session_sql_isolation'] = 'passed'
        cold_file = run_dir / 'cold-probe.json'
        code = 'import asyncio,sys; from tests.integration.test_report_context_integration import cold_probe; asyncio.run(cold_probe(*sys.argv[1:]))'
        process = await asyncio.to_thread(subprocess.run, [sys.executable, '-B', '-s', '-c', code,
            str(user_id), str(session), str(cold_file)], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=180)
        record['cold_probe'] = {'exit_code': process.returncode, 'stdout': process.stdout, 'stderr': process.stderr}
        assert process.returncode == 0, process.stderr
        record['cases']['ambiguous_without_dialogue'] = 'passed'
        async with database.session() as db:
            after = dict((await db.execute(text("SELECT id::text,md5(input::text || coalesce(result::text,'') || status) FROM reports"))).all())
        assert all(after[identity] == digest for identity, digest in baseline.items())
        record.update(status='passed', original_reports_unchanged=len(baseline))
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        (run_dir / 'acceptance.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Evidence:', run_dir)
        await database.aclose()
        await LLMFactory.aclose()


@pytest.mark.asyncio
async def test_live_tcp_supplement_commit_retains_selected_report_and_context():
    """Updated local service: partial inputs must resume without losing the selected finding."""
    settings = get_settings()
    database = Database(settings)
    record = {'status': 'running', 'transport': 'TCP HTTP + PG + real Agents/MCP/Docker', 'rounds': []}
    run_dir = PROJECT_ROOT / 'logs' / ('report_context_pending_' + uuid4().hex)
    run_dir.mkdir(parents=True)
    try:
        async with database.session() as db:
            user = await db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.created_at))
            rows = (await db.scalars(select(Report).where(Report.user_id == user.id,
                Report.status.in_(['done', 'partial'])).order_by(Report.created_at))).all()
            source = next(row for row in rows if any(len((step.get('response', {}).get('data') or {}).get('findings', [])) >= 2
                          for step in (row.result or {}).get('steps', []) if step.get('task_type') == 'code_review'))
            repository = await db.get(Repository, source.repo_id)
        from backend.core.repo_access import GitRepository
        commit = GitRepository(Path(repository.root_path), settings.repo_allowed_roots).clean_head()
        headers = {'Authorization': 'Bearer ' + create_access_token(user.id, settings)}
        async with httpx.AsyncClient(base_url=f'http://{settings.app_host}:{settings.app_port}', headers=headers, timeout=300) as client:
            async def ask(message, payload):
                body = {'session_id': str(source.session_id), 'task_type': 'auto', 'message': message, 'payload': payload}
                response = await client.post('/api/v1/unified/chat', json=body)
                assert response.status_code == 202, response.text
                item = {'input': body, 'report_id': response.json()['report_id']}
                record['rounds'].append(item)
                async with asyncio.timeout(300):
                    while True:
                        report = (await client.get(response.json()['result_url'])).json()
                        if report['status'] != 'processing':
                            break
                        await asyncio.sleep(.3)
                item['report'] = report
                return report
            pending = await ask(f'针对报告 {source.id} 第二个问题生成测试', {})
            assert pending['result']['kind'] == 'clarification'
            assert 'test_gen.commit' in pending['result']['missing_fields']
            completed = await ask('补充Commit，继续生成测试', {'commit': commit})
            result = completed['result']
            assert result['history_reference']['report_id'] == str(source.id)
            assert result['history_reference']['finding_index'] == 2 and result['agent_executed']
            execution = result['steps'][0]['response']['data']['execution']
            assert execution['execution_status'] in ('passed', 'test_failed'), execution
            assert result['steps'][0]['input']['commit'] == commit
            assert completed['input']['submitted']['payload'] == {'commit': commit}
            record['status'] = 'passed'
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        (run_dir / 'acceptance.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Evidence:', run_dir)
        await database.aclose()
