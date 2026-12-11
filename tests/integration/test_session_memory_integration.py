"""Opt-in real DeepSeek + production master/Review graphs; no DB or fake Agents."""
import json
from time import perf_counter
from uuid import uuid4

import pytest
import asyncio
import httpx
from fastapi import HTTPException
from sqlalchemy import select

from backend.agents.contracts import ExecutionContext
from backend.config import PROJECT_ROOT, get_settings
from backend.core import orchestrator as master
from backend.core.llm_factory import LLMFactory
from backend.core.auth import create_access_token
from backend.core.reports import ReportStore
from backend.db.models import User
from backend.db.session import Database

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_real_review_followups_and_independent_question(monkeypatch):
    settings = get_settings()
    if not settings.llm_configured:
        pytest.skip('Real DeepSeek key is not configured')
    evidence = PROJECT_ROOT / f'logs/session_memory_20261130/model_{uuid4().hex}.json'
    evidence.parent.mkdir(parents=True, exist_ok=True)
    record = {'model': settings.deepseek_model_chat, 'transport': 'production graphs; no HTTP/DB/browser',
              'rounds': [], 'model_calls': [], 'status': 'running'}
    original_intent, original_reply = master._intent_model, master._reply_model

    class RecordingModel:
        def __init__(self, model, role):
            self.model, self.role = model, role
        async def ainvoke(self, messages):
            call = {'role': self.role, 'messages': [m.model_dump(mode='json') for m in messages]}
            record['model_calls'].append(call)
            output = await self.model.ainvoke(messages)
            call['output'] = output.model_dump(mode='json') if hasattr(output, 'model_dump') else output
            return output
    monkeypatch.setattr(master, '_intent_model', lambda: RecordingModel(original_intent(), 'route'))
    monkeypatch.setattr(master, '_reply_model', lambda: RecordingModel(original_reply(), 'reply'))
    user, session = uuid4(), uuid4()
    record.update(user_id=str(user), session_id=str(session), thread_id=master.build_thread_id(str(user), str(session)))

    async def run(question, *, first=False):
        context = ExecutionContext(user_id=user, session_id=session, request_id=uuid4())
        request = master.OrchestratorRequest(session_id=session, message=question,
            task_type='code_review' if first else 'auto',
            payload={'patch': (PROJECT_ROOT / 'examples/diffs/sql_injection.diff').read_text(encoding='utf-8')} if first else {})
        started = perf_counter()
        result = await master.run_orchestrator(request, context=context)
        record['rounds'].append({'input': request.model_dump(mode='json'), 'request_id': str(context.request_id),
                                 'seconds': round(perf_counter() - started, 3), 'result': result.model_dump(mode='json')})
        return result
    try:
        review = await run('帮我审查登录查询模块。', first=True)
        assert review.status == 'done' and review.agent_executed, review.model_dump_json()
        assert 'app/users.py' in review.content and ('SQL' in review.content.upper() or '注入' in review.content)
        followup = await run('刚才发现的问题有哪些？')
        # Concrete task findings now require a real Report lookup; this graph-only probe has no DB.
        assert followup.kind == 'clarification' and not followup.agent_executed
        independent = await run('解释一下 Python 装饰器。')
        assert independent.status == 'done' and '装饰器' in independent.content
        assert 'app/users.py' not in independent.content and 'SQL' not in independent.content.upper()
        final_reply = [call for call in record['model_calls'] if call['role'] == 'reply'][-1]
        assert len(final_reply['messages']) == 2
        dialogue = await run('刚才解释的 Python 装饰器语法糖是什么意思？')
        assert dialogue.status == 'done' and not dialogue.agent_executed and '装饰器' in dialogue.content
        snapshot = await master.build_orchestrator_graph().aget_state({'configurable': {'thread_id': record['thread_id']}})
        record['saved_state'] = {**snapshot.values, 'messages': [m.model_dump(mode='json') for m in snapshot.values['messages']]}
        assert len(snapshot.values['messages']) == 8 and snapshot.values['step_results'] == []
        other = ExecutionContext(user_id=uuid4(), session_id=session, request_id=uuid4())
        isolated = await master.run_orchestrator(master.OrchestratorRequest(
            session_id=session, message='刚才解释的 Python 装饰器语法糖是什么意思？'), context=other)
        record['other_user_result'] = isolated.model_dump(mode='json')
        assert isolated.route_reason == 'history_unavailable' and not isolated.agent_executed
        record['status'] = 'passed'
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        evidence.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        await LLMFactory.aclose()


@pytest.mark.asyncio
async def test_live_http_review_followups_sse_and_owner_filter():
    """Requires the updated local service and existing DB; retains its test reports."""
    settings = get_settings()
    database = Database(settings)
    record = {'transport': 'TCP HTTP + real PostgreSQL + real DeepSeek', 'rounds': [], 'status': 'running'}
    evidence = PROJECT_ROOT / f'logs/session_memory_20261130/http_{uuid4().hex}.json'
    evidence.parent.mkdir(parents=True, exist_ok=True)
    session = uuid4()
    try:
        async with database.session() as db:
            user = await db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.created_at))
            assert user is not None, 'An existing active account is required'
            user_id = user.id
        headers = {'Authorization': 'Bearer ' + create_access_token(user_id, settings)}
        record.update(user_id=str(user_id), session_id=str(session),
                      thread_id=master.build_thread_id(str(user_id), str(session)))
        async with httpx.AsyncClient(base_url=f'http://{settings.app_host}:{settings.app_port}', headers=headers, timeout=180) as client:
            assert (await client.get('/api/v1/auth/me')).json()['id'] == str(user_id)
            for index, question in enumerate(('帮我审查登录查询模块。', '刚才发现的问题有哪些？',
                                               '第一个问题具体在哪里？', '解释一下 Python 装饰器。')):
                body = {'session_id': str(session), 'message': question,
                        'task_type': 'code_review' if index == 0 else 'auto',
                        'payload': {'patch': (PROJECT_ROOT / 'examples/diffs/sql_injection.diff').read_text(encoding='utf-8')} if index == 0 else {}}
                started = perf_counter()
                submitted = await client.post('/api/v1/unified/chat', json=body)
                assert submitted.status_code == 202, submitted.text
                urls = submitted.json()
                item = {'input': body, 'urls': urls}
                record['rounds'].append(item)
                if index == 0:
                    # Close the first real SSE connection while execution is ongoing.
                    async with client.stream('GET', urls['events_url']) as stream:
                        assert stream.status_code == 200
                        async for line in stream.aiter_lines():
                            if line.startswith('data:'):
                                item['disconnected_event'] = json.loads(line[5:])
                                break
                async with asyncio.timeout(180):
                    while True:
                        response = await client.get(urls['result_url'])
                        assert response.status_code == 200
                        report = response.json()
                        if report['status'] != 'processing':
                            break
                        await asyncio.sleep(.25)
                item.update(seconds=round(perf_counter() - started, 3), report=report)
                assert report['session_id'] == str(session) and report['status'] == 'done', report
                assert report['result']['agent_executed'] is (index == 0)
                if index in (0, 1):
                    assert 'SQL' in report['result']['content'].upper() or '注入' in report['result']['content']
                if index == 2:
                    assert 'app/users.py' in report['result']['content']
                if index == 3:
                    assert '装饰器' in report['result']['content'] and 'app/users.py' not in report['result']['content']
                events = await client.get(urls['events_url'])
                assert events.status_code == 200 and 'event: done' in events.text
                item['reconnected_sse'] = events.text
                assert (await client.get(urls['result_url'])).json()['session_id'] == str(session)
            # The real SQL owner predicate rejects another identity even for a known report/session.
            store = ReportStore(database)
            with pytest.raises(HTTPException) as denied:
                from uuid import UUID
                await store.get(UUID(record['rounds'][0]['urls']['report_id']), uuid4())
            assert denied.value.status_code == 404
            record['sql_other_owner_status'] = 404
            other_headers = {'Authorization': 'Bearer ' + create_access_token(uuid4(), settings)}
            denied_http = await client.get(record['rounds'][0]['urls']['result_url'], headers=other_headers)
            assert denied_http.status_code == 401
            record['nonexistent_user_http_status'] = 401
            record['status'] = 'passed'
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        evidence.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        await database.aclose()
