"""Opt-in current Review -> Test Gen acceptance with real PG/models/TCP MCP/Docker."""
import asyncio
import difflib
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text

from backend.config import PROJECT_ROOT, get_settings
from backend.core import orchestrator as master
from backend.core.auth import create_access_token
from backend.core.llm_factory import LLMFactory
from backend.core.repo_access import GitRepository
from backend.db.models import Repository, User
from backend.db.session import Database
from backend.main import create_app

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['normal', 'normal_auto', 'empty', 'review_failed', 'test_target_missing'])
async def test_real_current_review_drives_test_generation(monkeypatch, case):
    settings = get_settings()
    patch_path = PROJECT_ROOT / 'evaluation/datasets/oss_python_v1/sources/pr296.diff'
    if not settings.llm_configured or not patch_path.is_file():
        pytest.skip('Configured real model and existing PR296 source Diff are required')
    folder = PROJECT_ROOT / 'logs' / ('workflow_handoff_live_' + case + '_' + uuid4().hex)
    folder.mkdir(parents=True)
    record = {'case': case, 'status': 'running', 'transport': 'ASGI HTTP/JWT + real PG/model/TCP MCP/Docker',
              'model_calls': [], 'mcp_calls': [], 'agent_inputs': []}

    class RecordingModel:
        def __init__(self, model, role):
            self.model, self.role = model, role
        async def ainvoke(self, messages):
            call = {'role': self.role, 'messages': [item.model_dump(mode='json') for item in messages]}
            record['model_calls'].append(call)
            output = await self.model.ainvoke(messages)
            call['output'] = output.model_dump(mode='json') if hasattr(output, 'model_dump') else output
            return output

    from backend.agents.code_review import nodes as review_nodes
    from backend.agents.test_gen import nodes as test_nodes
    for module, name, role in [(master, '_intent_model', 'route'), (review_nodes, 'get_review_model', 'code_review'),
                               (test_nodes, 'get_test_model', 'test_gen')]:
        original = getattr(module, name)
        monkeypatch.setattr(module, name, lambda original=original, role=role: RecordingModel(original(), role))
    original_spec = master._agent_spec
    def observed_spec(task):
        schema, runner = original_spec(task)
        async def observed(request, *, context):
            record['agent_inputs'].append({'task_type': task, 'input': request.model_dump(mode='json'),
                'history': context.historical_context.model_dump(mode='json') if context.historical_context else None,
                'upstream': context.upstream_review.model_dump(mode='json') if context.upstream_review else None})
            return await runner(request, context=context)
        return schema, observed
    monkeypatch.setattr(master, '_agent_spec', observed_spec)
    from backend.mcp import client as mcp_client, agent_tools
    original_tool = mcp_client.call_mcp_tool
    async def observed_tool(name, arguments, **kwargs):
        call = {'name': name, 'arguments': arguments}
        record['mcp_calls'].append(call)
        result = await original_tool(name, arguments, **kwargs)
        call['result'] = result.model_dump(mode='json')
        return result
    monkeypatch.setattr(mcp_client, 'call_mcp_tool', observed_tool)
    monkeypatch.setattr(agent_tools, 'call_mcp_tool', observed_tool)
    database = Database(settings)
    try:
        async with database.session() as db:
            assert await db.scalar(text("select count(*) from reports where status='processing'")) == 0
            user = await db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.created_at))
            assert user is not None, 'An existing active owner is required'
            repositories = (await db.scalars(select(Repository).where(Repository.owner_id == user.id))).all()
            repository = next((row for row in repositories if (Path(row.root_path) / 'src/itsdangerous/timed.py').is_file()), None)
            assert repository is not None, 'An existing registered itsdangerous fixed source repository is required'
            before = dict((await db.execute(text("SELECT id::text,md5(input::text || coalesce(result::text,'') || status) FROM reports"))).all())
        commit = GitRepository(Path(repository.root_path), settings.repo_allowed_roots).clean_head()
        patch = patch_path.read_text(encoding='utf-8')
        if case == 'empty':
            source = (Path(repository.root_path) / 'src/itsdangerous/timed.py').read_text(encoding='utf-8')
            patch = ('diff --git a/src/itsdangerous/timed.py b/src/itsdangerous/timed.py\n' + ''.join(difflib.unified_diff(
                ('# Signing helpers.\n' + source).splitlines(keepends=True), source.splitlines(keepends=True),
                fromfile='a/src/itsdangerous/timed.py', tofile='b/src/itsdangerous/timed.py')))
        elif case == 'review_failed':
            patch = 'This is not a unified Git Diff.'
        test_payload = {'path': 'src/itsdangerous/timed.py'}
        if case == 'test_target_missing':
            test_payload['symbol'] = 'missing_workflow_target'
        body = {'session_id': str(uuid4()), 'task_type': 'auto' if case == 'normal_auto' else 'review_then_test', 'repo_id': str(repository.id),
            'message': '审查当前模块，并针对本轮发现的问题生成和执行回归测试。',
            'payload': {'code_review': {'patch': patch, 'context_commit': commit}, 'test_gen': test_payload}}
        record['request'] = body
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://acceptance',
                    headers={'Authorization': 'Bearer ' + create_access_token(user.id, settings)}) as client:
                accepted = await client.post('/api/v1/unified/chat', json=body)
                assert accepted.status_code == 202, accepted.text
                identity = accepted.json()['report_id']
                service = app.state.report_service
                if service.tasks:
                    await asyncio.wait_for(asyncio.gather(*list(service.tasks)), timeout=300)
                report = (await client.get('/api/v1/reports/' + identity)).json()
                record['report'] = report
        result = report['result']
        assert result['kind'] == 'workflow', result
        steps = result['steps']
        review = steps[0]['response']
        if case == 'review_failed':
            assert report['status'] == 'failed' and len(steps) == 1 and review['error']
            assert not any(item['task_type'] == 'test_gen' for item in record['agent_inputs'])
        elif case == 'empty':
            assert review['status'] == 'done' and review['data']['findings'] == []
            assert len(steps) == 1 and '未生成或执行测试' in result['content']
            assert not any(item['name'] == 'run_pytest' for item in record['mcp_calls'])
        else:
            assert review['status'] in ('done', 'partial') and review['data']['findings']
            assert len(steps) == 2
            target = next(item for item in record['agent_inputs'] if item['task_type'] == 'test_gen')
            upstream = target['upstream']
            assert target['history'] is None and upstream['reference']['report_id'] == identity
            assert steps[1]['upstream_reference']['report_id'] == identity
            effective = report['input']['payload']
            if body['task_type'] == 'review_then_test':
                effective = effective['test_gen']
            assert target['input'] == steps[1]['input'] == effective
            assert report['input']['submitted'] == body
            for finding in upstream['result']['findings']:
                assert {key: value for key, value in finding.items() if key != 'index'} == review['data']['findings'][finding['index'] - 1]
            if case == 'test_target_missing':
                assert report['status'] == 'partial' and steps[1]['status'] == 'failed'
                assert steps[1]['response']['error']['code'] == 'SYMBOL_NOT_FOUND'
            else:
                calls = [item for item in record['model_calls'] if item['role'] == 'test_gen']
                assert len(calls) == 1
                message = next(item['content'] for item in calls[0]['messages']
                               if item['content'].startswith('本轮组合任务的上游Code Review实际结果'))
                assert json.loads(message.split('\n', 2)[1]) == upstream
                output = calls[0]['output']
                assert 'TimestampSigner' in output['generated_code'] and 'unsign' in output['generated_code']
                descriptions = '\n'.join(item['description'] for item in output['scenarios'])
                for finding in upstream['result']['findings']:
                    assert re.search(rf"finding\s*#?\s*{finding['index']}\b", descriptions, re.I), output['scenarios']
                execution = steps[1]['response']['data']['execution']
                assert execution['execution_status'] in ('passed', 'test_failed'), execution
                assert any(item['name'] == 'run_pytest' and item.get('result') == execution for item in record['mcp_calls'])
                assert report['status'] == ('done' if review['status'] == 'done' and execution['execution_status'] == 'passed' else 'partial')
                assert steps[1]['response']['data']['artifact']
        async with database.session() as db:
            after = dict((await db.execute(text("SELECT id::text,md5(input::text || coalesce(result::text,'') || status) FROM reports"))).all())
        assert all(after[identity] == digest for identity, digest in before.items())
        record.update(status='passed', original_reports_unchanged=len(before))
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        (folder / 'acceptance.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Evidence:', folder)
        await database.aclose()
        await LLMFactory.aclose()


@pytest.mark.asyncio
async def test_live_tcp_workflow_artifact_and_followup():
    """Updated running backend, actual artifact endpoint and owner-scoped workflow followup."""
    settings = get_settings()
    database = Database(settings)
    folder = PROJECT_ROOT / 'logs' / ('workflow_handoff_tcp_' + uuid4().hex)
    folder.mkdir(parents=True)
    record = {'status': 'running', 'transport': 'TCP HTTP + real PG/Agents/MCP/Docker', 'rounds': []}
    try:
        async with database.session() as db:
            assert await db.scalar(text("select count(*) from reports where status='processing'")) == 0
            user = await db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.created_at))
            repositories = (await db.scalars(select(Repository).where(Repository.owner_id == user.id))).all()
            repository = next(row for row in repositories if (Path(row.root_path) / 'src/itsdangerous/timed.py').is_file())
        commit = GitRepository(Path(repository.root_path), settings.repo_allowed_roots).clean_head()
        patch = (PROJECT_ROOT / 'evaluation/datasets/oss_python_v1/sources/pr296.diff').read_text(encoding='utf-8')
        session = str(uuid4())
        async with httpx.AsyncClient(base_url=f'http://{settings.app_host}:{settings.app_port}', timeout=300,
                headers={'Authorization': 'Bearer ' + create_access_token(user.id, settings)}) as client:
            async def ask(body):
                accepted = await client.post('/api/v1/unified/chat', json=body)
                assert accepted.status_code == 202, accepted.text
                identity = accepted.json()['report_id']
                item = {'request': body, 'report_id': identity}
                record['rounds'].append(item)
                async with asyncio.timeout(300):
                    while True:
                        response = await client.get('/api/v1/reports/' + identity)
                        assert response.status_code == 200, response.text
                        report = response.json()
                        if report['status'] != 'processing':
                            item['report'] = report
                            return report
                        await asyncio.sleep(.5)
            report = await ask({'session_id': session, 'task_type': 'auto', 'repo_id': str(repository.id),
                'message': '审查本轮Diff，并针对发现的问题生成和执行测试。',
                'payload': {'code_review': {'patch': patch, 'context_commit': commit}, 'test_gen': {}}})
            result = report['result']
            assert result['task_type'] == 'review_then_test' and len(result['steps']) == 2
            review, tests = result['steps']
            finding = review['response']['data']['findings'][0]
            assert tests['upstream_reference']['report_id'] == report['report_id'] and 1 in tests['finding_indices']
            assert tests['input']['path'] == finding['location']['file_path']
            execution = tests['response']['data']['execution']
            assert execution['execution_status'] in ('passed', 'test_failed'), execution
            assert result['status'] == ('done' if review['status'] == 'done' and tests['status'] == 'done' else 'partial')
            artifact = await client.get('/api/v1/reports/' + report['report_id'] + '/artifact')
            assert artifact.status_code == 200, artifact.text
            record['artifact'] = artifact.json()
            assert 'TimestampSigner' in record['artifact']['content'] and 'unsign' in record['artifact']['content']
            followup = await ask({'session_id': session, 'task_type': 'auto',
                'message': f"报告 {report['report_id']} 第一个问题具体在哪里？", 'payload': {}})
            assert not followup['result']['agent_executed']
            assert followup['result']['history_reference'] == {
                'report_id': report['report_id'], 'task_type': 'code_review', 'finding_index': 1}
            assert finding['evidence'] in followup['result']['content']
        record['status'] = 'passed'
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        (folder / 'acceptance.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Evidence:', folder)
        await database.aclose()
