"""Real app-role commits + JWT/ASGI/SSE; temporary accounts cleaned by Owner."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.config import PROJECT_ROOT, get_settings
from backend.core.auth import hash_password
from backend.core import reports
from backend.db.models import Report, User
from backend.main import create_app

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_real_report_lifecycle_jwt_sse_and_isolation(monkeypatch):
    password = os.environ.get('DEVAGENT_TEST_OWNER_PASSWORD')
    if not password:
        pytest.skip('Process-only Owner credential required for temporary accounts and cleanup')
    settings = get_settings().model_copy(update={'deepseek_api_key': None})
    owner = create_async_engine(settings.database_url.set(username='eduagent_user', password=password),
                                echo=False, hide_parameters=True)
    user_ids, report_ids = [uuid4(), uuid4()], []
    usernames = ['http_fixture_' + value.hex for value in user_ids]
    login_password = 'temporary-http-' + uuid4().hex
    output = Path(os.environ.get('DEVAGENT_HTTP_DB_RESULT_PATH',
                                 PROJECT_ROOT / 'docs/environment_checks/s7_http_database.json')).resolve()
    if not output.is_relative_to(PROJECT_ROOT / 'docs/environment_checks') or output.exists():
        await owner.dispose()
        raise ValueError('Choose a new evidence file in docs/environment_checks')
    record = {'status': 'started', 'transport': 'real ASGI HTTP and SSE, no TCP listener',
              'database': 'devagent', 'runtime_role': None, 'owner_used_only_for_fixture_setup_cleanup': True,
              'model_calls': 0, 'report_ids': [], 'checks': {}, 'cleanup': 'pending'}
    protected = [PROJECT_ROOT / '.env', PROJECT_ROOT / 'requirements.txt']
    before_hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in protected}
    started = perf_counter()
    original = reports.run_orchestrator
    gate_session, entered, release = uuid4(), asyncio.Event(), asyncio.Event()
    app = create_app(settings)

    def forbidden(*args, **kwargs):
        record['model_calls'] += 1
        raise AssertionError('Model use forbidden in this database acceptance')
    from backend.core.llm_factory import LLMFactory
    from backend.core import orchestrator
    monkeypatch.setattr(LLMFactory, 'get_llm', forbidden)
    monkeypatch.setattr(orchestrator, '_intent_model', forbidden)

    async def controlled_timing(request, *, context):
        if request.session_id == gate_session:
            entered.set()
            await asyncio.wait_for(release.wait(), timeout=15)
            await context.emit('progress', {'stage': 'controlled_gate_released'})
        return await original(request, context=context)
    monkeypatch.setattr(reports, 'run_orchestrator', controlled_timing)

    async def wait_finished():
        service = app.state.report_service
        if service.tasks:
            await asyncio.wait_for(asyncio.gather(*list(service.tasks)), timeout=15)

    def parse_events(value):
        events = []
        for packet in value.replace('\r\n', '\n').split('\n\n'):
            lines = packet.splitlines()
            event = next((line[7:] for line in lines if line.startswith('event: ')), None)
            data = next((line[6:] for line in lines if line.startswith('data: ')), None)
            if event and data:
                events.append({'event': event, 'data': json.loads(data)})
        return events

    try:
        async with owner.connect() as connection:
            assert await connection.scalar(text('SELECT current_database()')) == 'devagent'
            baseline = {table: await connection.scalar(text(f'SELECT count(*) FROM public.{table}'))
                        for table in ('users', 'repositories', 'reports')}
            assert await connection.scalar(select(func.count()).select_from(Report).where(
                Report.status == 'processing')) == 0, 'Existing processing reports: stop rather than interrupt them'
        record['baseline_counts'] = baseline
        async with owner.begin() as connection:
            for identity, name in zip(user_ids, usernames):
                await connection.execute(insert(User).values(id=identity, username=name,
                                                            password_hash=hash_password(login_password)))
        async with app.router.lifespan_context(app):
            database = app.state.database
            async with database.session() as db:
                assert (await db.execute(text('SELECT current_user,current_database()'))).one() == ('devagent_user', 'devagent')
                record['runtime_role'] = 'devagent_user'
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                headers = []
                for name in usernames:
                    response = await client.post('/api/v1/auth/login', json={'username': name, 'password': login_password})
                    assert response.status_code == 200
                    headers.append({'Authorization': 'Bearer ' + response.json()['access_token']})
                record['checks']['two_real_logins'] = True
                response = await client.post('/api/v1/unified/chat', headers=headers[0], json={
                    'session_id': str(gate_session), 'task_type': 'auto', 'message': '你好'})
                assert response.status_code == 202, response.text
                accepted = response.json()
                identity = UUID(accepted['report_id'])
                report_ids.append(identity)
                await asyncio.wait_for(entered.wait(), timeout=10)
                async with database.session() as db:
                    row = await db.get(Report, identity)
                    assert row.status == 'processing' and row.result is None and row.user_id == user_ids[0]
                    assert row.input['session_id'] == str(gate_session)
                record['checks']['committed_processing_visible_to_independent_session'] = True
                assert (await client.get(accepted['result_url'], headers=headers[0])).json()['status'] == 'processing'
                stream = asyncio.create_task(client.get(accepted['events_url'], headers=headers[0]))
                try:
                    async def subscribed():
                        while not app.state.report_service.bus.subscribers.get(identity):
                            await asyncio.sleep(0.01)
                    await asyncio.wait_for(subscribed(), timeout=5)
                    release.set()
                    response = await asyncio.wait_for(stream, timeout=15)
                finally:
                    if not stream.done():
                        stream.cancel()
                        await asyncio.gather(stream, return_exceptions=True)
                events = parse_events(response.text)
                assert [event['event'] for event in events] == ['progress', 'progress', 'result', 'done']
                assert events[-1]['data']['report_saved'] is True
                record['sse_events'] = events
                await wait_finished()
                detail = (await client.get(accepted['result_url'], headers=headers[0])).json()
                async with database.session() as db:
                    row = await db.get(Report, identity)
                    assert row.status == 'done' and row.finished_at is not None
                    assert row.result == detail['result'] == events[-2]['data']['result']
                record['checks']['committed_terminal_matches_http_and_sse'] = True

                # Actual master clarification and actual Review parser failure: both avoid models.
                for task_type, payload, expected in [('test_gen', {}, 'partial'),
                                                     ('code_review', {'patch': 'invalid diff'}, 'failed')]:
                    item = await client.post('/api/v1/unified/chat', headers=headers[0], json={
                        'session_id': str(uuid4()), 'task_type': task_type, 'payload': payload})
                    assert item.status_code == 202
                    urls = item.json()
                    report_ids.append(UUID(urls['report_id']))
                    await wait_finished()
                    detail = (await client.get(urls['result_url'], headers=headers[0])).json()
                    assert detail['status'] == expected
                    events = parse_events((await client.get(urls['events_url'], headers=headers[0])).text)
                    assert events[-1]['data']['report_saved'] is True
                    assert events[0]['event'] == ('error' if expected == 'failed' else 'result')
                    record.setdefault('terminal_cases', []).append({'task_type': task_type, 'status': expected,
                                                                     'events': events})
                for suffix in ('', '/events'):
                    assert (await client.get(accepted['result_url'] + suffix, headers=headers[1])).status_code == 404
                assert (await client.get('/api/v1/reports', headers=headers[1])).json()['items'] == []
                listing = (await client.get('/api/v1/reports?limit=50', headers=headers[0])).json()['items']
                assert {item['report_id'] for item in listing} == set(map(str, report_ids))
                assert (await client.get(accepted['result_url'])).status_code == 401
                record['checks']['owner_list_detail_sse_isolation'] = True
                record['checks']['partial_failed_terminal_persistence'] = True
        assert app.state.database.engine.pool.checkedout() == 0
        assert not app.state.report_service.tasks and not app.state.report_service.bus.subscribers
        assert record['model_calls'] == 0
        record['status'] = 'passed'
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        release.set()
        if app.state.report_service is not None:
            await app.state.report_service.aclose()
        try:
            async with owner.begin() as connection:
                # Account UUIDs are generated by this fixture only; no broad data cleanup.
                deleted_reports = await connection.execute(delete(Report).where(Report.user_id.in_(user_ids)))
                await connection.execute(delete(User).where(User.id.in_(user_ids)))
            async with owner.connect() as connection:
                assert await connection.scalar(select(func.count()).select_from(User).where(User.id.in_(user_ids))) == 0
                assert await connection.scalar(select(func.count()).select_from(Report).where(Report.user_id.in_(user_ids))) == 0
                after = {table: await connection.scalar(text(f'SELECT count(*) FROM public.{table}'))
                         for table in ('users', 'repositories', 'reports')}
            record.update(cleanup='verified_own_fixture_rows_removed', removed_reports=deleted_reports.rowcount,
                          after_counts=after)
            if 'baseline_counts' in record:
                assert after == record['baseline_counts']
        finally:
            await owner.dispose()
            record.update(report_ids=list(map(str, report_ids)), seconds=round(perf_counter()-started, 3),
                          protected_config_hashes_unchanged=all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == sha
                                                              for p, sha in before_hashes.items()))
            with output.open('x', encoding='utf-8') as file:
                json.dump(record, file, ensure_ascii=False, indent=2)
