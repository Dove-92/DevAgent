"""Agent nodes -> real TCP MCP -> real PG/Git/Docker, with authored test input."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import socket
from time import perf_counter
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import create_async_engine
import uvicorn

from backend.agents.contracts import ExecutionContext
from backend.config import PROJECT_ROOT, get_settings
from backend.core import test_context, test_runner
from backend.core.code_loader import chunk_source
from backend.core.repo_access import GitRepository, RepositoryCatalog
from backend.core.reports import ReportStore
from backend.db.models import User, Repository, Report
from backend.main import create_app
from scripts.prepare_demo_repository import prepare_demo_repository

pytestmark = pytest.mark.integration
CODE = '''import os
import pytest
from accounts import normalize_username

def test_normal():
    assert os.getuid() == 10001
    assert not os.path.exists('/var/run/docker.sock')
    assert normalize_username(' Alice ') == 'alice'

def test_boundary():
    assert normalize_username('') == ''

def test_exception():
    with pytest.raises(AttributeError):
        normalize_username(None)
'''


@pytest.mark.asyncio
async def test_nodes_real_mcp_and_one_controlled_pytest(monkeypatch):
    if os.environ.get('DEVAGENT_RUN_DOCKER_TESTS') != '1' or not os.environ.get('DEVAGENT_TEST_OWNER_PASSWORD'):
        pytest.skip('Explicit Docker opt-in and process-only Owner fixture credential required')
    output = Path(os.environ.get('DEVAGENT_AGENT_MCP_RESULT_PATH',
                                PROJECT_ROOT / 'docs/environment_checks/s8_agent_mcp.json')).resolve()
    if output.exists() or not output.is_relative_to(PROJECT_ROOT / 'docs/environment_checks'):
        raise ValueError('Choose a new evidence file in docs/environment_checks')
    record = {'status': 'started', 'transport': 'TCP HTTP 127.0.0.1:8010 + official MCP SDK',
              'model_calls': 0, 'test_input': 'assistant-authored controlled pytest, not LLM generation',
              'retrieval': 'controlled source selection; no BGE, Milvus search or Reranker evaluation',
              'cleanup': 'pending'}
    started = perf_counter()
    free = psutil.virtual_memory().available / 2**20
    record['start_available_ram_mib'] = round(free, 2)
    # Do not replace an existing listener or rebuild/pull the Runner image.
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 8010))
    image = test_runner.trusted_image()
    record['runner_image'] = image
    settings = get_settings().model_copy(update={'deepseek_api_key': None})
    owner = create_async_engine(settings.database_url.set(username='eduagent_user',
        password=os.environ['DEVAGENT_TEST_OWNER_PASSWORD']), hide_parameters=True, echo=False)
    user_id, report_id, session_id = uuid4(), uuid4(), uuid4()
    repo_id, server, serving, database = None, None, None, None
    protected = [PROJECT_ROOT / '.env', PROJECT_ROOT / 'requirements.txt']
    hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in protected}
    minimum_ram, observed = free, []
    try:
        async with owner.connect() as connection:
            assert await connection.scalar(select(func.count()).select_from(User).where(User.is_active.is_(True))) == 0, 'MCP requires one temporary identity; existing active users require a separate fixture strategy'
            baseline = {table: await connection.scalar(select(func.count()).select_from(model))
                        for table, model in [('users', User), ('repositories', Repository), ('reports', Report)]}
        record['baseline_counts'] = baseline
        async with owner.begin() as connection:
            await connection.execute(insert(User).values(id=user_id, username='mcp_fixture_' + user_id.hex,
                                                         password_hash='not-a-login-fixture'))
        root = prepare_demo_repository()
        catalog = RepositoryCatalog(settings)
        try:
            repo_id = catalog.register(root, 'mcp-fixture-' + user_id.hex, user_id)
        finally:
            catalog.close()
        git = GitRepository(root, settings.repo_allowed_roots)
        commit = git.clean_head()
        source = git.read_blob(git.files(commit)['accounts.py'])
        chunks, _ = chunk_source(repo_id, commit, 'accounts.py', source)
        chunk = next(item for item in chunks if item.source.symbol == 'normalize_username')
        request = {'repo_id': str(repo_id), 'session_id': str(session_id), 'commit': commit,
                   'path': 'accounts.py', 'symbol': 'normalize_username', 'expected_behavior': 'Strip whitespace, lowercase, empty stays empty; None raises AttributeError.',
                   'profile': 'python311-basic'}
        async with owner.begin() as connection:
            # Fixture metadata only; no vectors are created or claimed to exist.
            await connection.execute(Repository.__table__.update().where(Repository.id == repo_id).values(
                index_status='ready', indexed_commit=commit))
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=8010, loop='asyncio',
                                             log_level='warning', access_log=False))
        serving = asyncio.create_task(server.serve())
        async def wait_started():
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError('Temporary backend failed to start')
                await asyncio.sleep(.02)
        await asyncio.wait_for(wait_started(), timeout=10)
        database = app.state.database
        async with database.session() as db:
            db.add(Report(id=report_id, user_id=user_id, repo_id=repo_id, session_id=session_id,
                          task_type='test_gen', status='processing', input={'task_type': 'test_gen', 'payload': request}))
        context = ExecutionContext(user_id=user_id, session_id=session_id, request_id=report_id, use_mcp=True)
        runtime = SimpleNamespace(context=context)
        from backend.mcp import client
        actual_call = client.call_mcp_tool
        async def observed_call(name, args, **kwargs):
            result = await actual_call(name, args, **kwargs)
            observed.append({'tool': name, 'agent': kwargs.get('agent_type'), 'arguments': args})
            return result
        monkeypatch.setattr(client, 'call_mcp_tool', observed_call)
        from backend.mcp import agent_tools
        monkeypatch.setattr(agent_tools, 'call_mcp_tool', observed_call)
        from backend.agents.code_review import nodes as review
        from backend.agents.repo_qa import nodes as qa
        from backend.agents.bug_locator import nodes as bug
        from backend.agents.test_gen import nodes as gen
        from backend.core.llm_factory import LLMFactory
        def forbidden(*args, **kwargs):
            record['model_calls'] += 1
            raise AssertionError('Model inference forbidden in this tool-chain acceptance')
        monkeypatch.setattr(LLMFactory, 'get_llm', forbidden)
        monkeypatch.setattr(qa.BGEMEmbedder, 'get_instance', forbidden)
        monkeypatch.setattr(qa.BGEReranker, 'get_instance', forbidden)
        patch = (PROJECT_ROOT / 'examples/diffs/sql_injection.diff').read_text(encoding='utf-8')
        review_state = {'input': {'patch': patch}}
        review_state.update(review.parse_diff_node(review_state))
        assert review.load_context_node(review_state)['context_blocks'] and not observed
        record['code_review'] = 'Diff-only parser/context; no unnecessary MCP calls or LLM review'
        def selected_retrieval(*args):
            assert args[2] and args[2][0].commit == commit
            return {'selected_sources': [chunk.source.model_dump(mode='json')]}
        monkeypatch.setattr(qa, 'prepare_retrieval', selected_retrieval)
        result = await qa.retrieve_node({'input': {'repo_id': str(repo_id), 'session_id': str(session_id),
                'question': 'Explain `normalize_username`'}}, runtime)
        assert result['selected_sources']
        monkeypatch.setattr(bug, 'prepare_context', lambda *a: {'selected_sources': [chunk.source.model_dump(mode='json')]})
        await bug.load_context_node({'input': {'repo_id': str(repo_id), 'commit': commit, 'traceback': 'AttributeError: None'},
                                     'parsed_trace': {}}, runtime)
        state = {'input': request, 'generated_code': CODE, 'scenarios': [
            {'category': kind, 'description': kind, 'expected': expected} for kind, expected in
            [('normal', 'alice'), ('boundary', 'empty'), ('exception', 'AttributeError')]]}
        state.update(await gen.load_target_node(state, runtime))
        state.update(await gen.validate_tests_node(state, runtime))
        assert state['tests_valid']
        node = asyncio.create_task(gen.execute_tests_node(state, runtime))
        while not node.done():
            available = psutil.virtual_memory().available / 2**20
            minimum_ram = min(minimum_ram, available)
            await asyncio.sleep(.05)
        state.update(await node)
        assert state['execution']['execution_status'] == 'passed', state['execution']
        final = gen.aggregate_node(state)['result']
        assert final['status'] == 'done' and state['execution']['counts']['passed'] == 3
        await ReportStore(database).finish(report_id, user_id, 'done', final)
        saved = await ReportStore(database).get(report_id, user_id)
        assert saved['result']['data']['execution'] == state['execution']
        artifact = test_context.artifact_directory(report_id)
        evidence = json.loads((artifact / 'execution_evidence.json').read_text(encoding='utf-8'))
        assert evidence['removed'] and evidence['host_config']['NetworkMode'] == 'none'
        assert evidence['host_config']['ReadonlyRootfs'] and evidence['host_config']['Memory'] == 512*1024**2
        assert evidence['user'] == '10001:10001'
        assert record['model_calls'] == 0
        record.update(status='passed', repository=str(repo_id), commit=commit, report_id=str(report_id),
                      source_root=str(root), artifact_root=str(artifact), execution=state['execution'],
                      pytest_sha256=hashlib.sha256(CODE.encode()).hexdigest(), protocol_calls=observed,
                      container_id=evidence['container_id'], container_removed=evidence['removed'])
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        if server is not None:
            server.should_exit = True
        if serving is not None:
            await asyncio.wait_for(serving, timeout=25)
        try:
            async with owner.begin() as connection:
                await connection.execute(delete(Report).where(Report.user_id == user_id))
                await connection.execute(delete(Repository).where(Repository.owner_id == user_id))
                await connection.execute(delete(User).where(User.id == user_id))
            async with owner.connect() as connection:
                counts = {table: await connection.scalar(select(func.count()).select_from(model))
                          for table, model in [('users', User), ('repositories', Repository), ('reports', Report)]}
            record.update(cleanup='own_fixture_rows_removed; source/artifacts retained as evidence', after_counts=counts)
            if 'baseline_counts' in record:
                assert counts == record['baseline_counts']
        finally:
            await owner.dispose()
            record.update(seconds=round(perf_counter()-started, 3), minimum_available_ram_mib=round(minimum_ram, 2),
                          protected_hashes_unchanged=all(hashlib.sha256(Path(path).read_bytes()).hexdigest() == value
                                                       for path, value in hashes.items()))
            with output.open('x', encoding='utf-8') as file:
                json.dump(record, file, ensure_ascii=False, indent=2)
