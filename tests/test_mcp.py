"""Real local MCP protocol with controlled DB/runner; real fixed-commit Git reads."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tests.test_service import config
from backend.main import create_app
from backend.core.repo_access import GitRepository
from backend.mcp import dev_tools_server as server
from backend.mcp.client import call_mcp_tool
from backend.agents.contracts import ExecutionContext
from backend.db.models import User
from scripts.prepare_demo_repository import prepare_demo_repository


@pytest.fixture
def tool_app(config, tmp_path, monkeypatch):
    user, repo = uuid4(), uuid4()
    root = prepare_demo_repository(tmp_path / 'repos')
    config = config.model_copy(update={'repo_allowed_roots': (tmp_path / 'repos',)})
    git = GitRepository(root, config.repo_allowed_roots)
    commit = git.clean_head()
    trusted = ExecutionContext(user_id=user, session_id=uuid4(), request_id=uuid4())
    state = SimpleNamespace(users=[user], inactive=set(), report=SimpleNamespace(id=trusted.request_id,
        user_id=user, session_id=trusted.session_id, repo_id=repo, status='processing'), calls=[])
    class Catalog:
        def __init__(self, settings):
            pass
        @contextmanager
        def read_locked(self, repo_id, owner):
            if repo_id != repo or owner != user:
                raise server.failure('REPOSITORY_NOT_FOUND', 'Unavailable.')
            yield SimpleNamespace(record=SimpleNamespace(root_path=str(root)))
        def close(self):
            pass
    monkeypatch.setattr(server, 'RepositoryCatalog', Catalog)
    class DB:
        @asynccontextmanager
        async def session(self):
            yield self
        async def scalars(self, query):
            return SimpleNamespace(all=lambda: state.users)
        async def scalar(self, query):
            state.calls.append(str(query))
            params = query.compile().params
            if query.column_descriptions[0]['entity'] is User:
                identity = params['id_1']
                return identity if identity in state.users and identity not in state.inactive else None
            row = state.report
            if row is None or any(getattr(row, key.rsplit('_', 1)[0], None) != value for key, value in params.items()):
                return None
            return row.id if query.column_descriptions[0]['name'] == 'id' else row
        async def aclose(self):
            pass
    app = create_app(config)
    app.state.database = DB()
    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 headers=headers, timeout=timeout, auth=auth, trust_env=False)
    return SimpleNamespace(app=app, settings=config, state=state, factory=factory,
                           user=user, repo=repo, commit=commit, root=root, trusted=trusted)


@pytest.mark.asyncio
async def test_sdk_initialize_list_read_search(tool_app):
    ctx = tool_app
    async with ctx.app.router.lifespan_context(ctx.app):
        async with ctx.factory(headers={'Authorization': 'Bearer ' + ctx.settings.mcp_api_key.get_secret_value()}) as client:
            async with streamable_http_client('http://127.0.0.1:8010/mcp/dev-tools/mcp', http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    assert {item.name for item in tools.tools} == set(server.TOOLS)
        result = await call_mcp_tool('read_file', {'repo_id': str(ctx.repo), 'commit': ctx.commit,
            'path': 'accounts.py', 'end_line': 14}, settings=ctx.settings, httpx_client_factory=ctx.factory,
            context=ctx.trusted, agent_type='repo_qa')
        assert result.source.commit == ctx.commit and result.source.file_path == 'accounts.py'
        assert 'class AccountStore' in result.content
        from hashlib import sha256
        assert result.source.content_hash == sha256(result.content.encode()).hexdigest()
        result = await call_mcp_tool('search_code', {'repo_id': str(ctx.repo), 'commit': ctx.commit,
            'query': 'def create', 'limit': 2}, settings=ctx.settings, httpx_client_factory=ctx.factory,
            context=ctx.trusted, agent_type='repo_qa')
        assert result.items and all(item.source.commit == ctx.commit for item in result.items)
        result = await call_mcp_tool('search_code', {'repo_id':str(ctx.repo), 'commit':ctx.commit,
            'query': '.*'}, settings=ctx.settings, httpx_client_factory=ctx.factory,
            context=ctx.trusted, agent_type='repo_qa')
        assert not result.items  # Literal query, not a regular expression.


@pytest.mark.asyncio
async def test_gateway_auth_allowlist_and_argument_limits(tool_app):
    ctx = tool_app
    key = ctx.settings.mcp_api_key.get_secret_value()
    async with ctx.app.router.lifespan_context(ctx.app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ctx.app), base_url='http://127.0.0.1:8010') as client:
            url = '/mcp/dev-tools/mcp'
            assert (await client.get(url)).status_code == 401
            assert (await client.get(url, headers={'Authorization': 'Bearer wrong'})).status_code == 401
            headers = {'Authorization': 'Bearer ' + key}
            headers.update({'X-DevAgent-User':str(ctx.user), 'X-DevAgent-Session':str(ctx.trusted.session_id),
                            'X-DevAgent-Request':str(ctx.trusted.request_id), 'X-DevAgent-Agent':'test_gen'})
            for name, args, expected in [('shell', {}, 403),
                ('read_file', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'path': '../secret.py', 'end_line': 1}, 422),
                ('read_file', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'path': 'accounts.py', 'end_line': 301}, 422),
                ('search_code', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'query': 'x', 'command': 'whoami'}, 422),
                ('run_pytest', {'report_id': str(uuid4()), 'profile': 'arbitrary'}, 422)]:
                headers['X-DevAgent-Agent'] = 'test_gen' if name == 'run_pytest' else 'repo_qa'
                reply = await client.post(url, headers=headers, json={'jsonrpc':'2.0', 'id':1,
                    'method':'tools/call', 'params':{'name':name,'arguments':args}})
                assert reply.status_code == expected
                assert key not in reply.text
            assert (await client.post(url, headers=headers, content=b'x' * (1024*1024+1))).status_code == 413


@pytest.mark.asyncio
async def test_identity_and_repository_errors_are_tool_errors(tool_app):
    ctx = tool_app
    async with ctx.app.router.lifespan_context(ctx.app):
        for users, repo in [([], ctx.repo), ([ctx.user], uuid4())]:
            ctx.state.users = users
            with pytest.raises(Exception, match='Local MCP call failed'):
                await call_mcp_tool('read_file', {'repo_id':str(repo), 'commit':ctx.commit, 'path':'accounts.py',
                    'end_line':1}, settings=ctx.settings, httpx_client_factory=ctx.factory,
                    context=ctx.trusted, agent_type='repo_qa')
        ctx.state.users = [ctx.user, uuid4()]
        result = await call_mcp_tool('read_file', {'repo_id':str(ctx.repo), 'commit':ctx.commit,
            'path':'accounts.py', 'end_line':1}, settings=ctx.settings, httpx_client_factory=ctx.factory,
            context=ctx.trusted, agent_type='repo_qa')
        assert result.source.repository == ctx.repo


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch',['inactive','unknown','report_owner','session','request','repository','finished'])
async def test_trusted_context_must_match_active_user_and_processing_report(tool_app,mismatch):
    ctx=tool_app;trusted=ctx.trusted
    if mismatch=='inactive':ctx.state.inactive.add(ctx.user)
    elif mismatch=='unknown':trusted=trusted.model_copy(update={'user_id':uuid4()})
    elif mismatch=='report_owner':ctx.state.report.user_id=uuid4()
    elif mismatch=='session':trusted=trusted.model_copy(update={'session_id':uuid4()})
    elif mismatch=='request':trusted=trusted.model_copy(update={'request_id':uuid4()})
    elif mismatch=='repository':ctx.state.report.repo_id=uuid4()
    else:ctx.state.report.status='done'
    async with ctx.app.router.lifespan_context(ctx.app):
        with pytest.raises(Exception,match='Local MCP call failed'):
            await call_mcp_tool('read_file',{'repo_id':str(ctx.repo),'commit':ctx.commit,'path':'accounts.py','end_line':1},
                settings=ctx.settings,httpx_client_factory=ctx.factory,context=trusted,agent_type='repo_qa')


@pytest.mark.asyncio
async def test_service_key_does_not_supply_missing_user_context(tool_app):
    from mcp.server.fastmcp.exceptions import ToolError
    ctx=tool_app
    args={'repo_id':str(ctx.repo),'commit':ctx.commit,'path':'accounts.py','end_line':1}
    with pytest.raises(ValueError,match='Trusted execution context'):
        await call_mcp_tool('read_file',args,settings=ctx.settings,httpx_client_factory=ctx.factory)
    async with ctx.app.router.lifespan_context(ctx.app):
        async with ctx.factory(headers={'Authorization':'Bearer '+ctx.settings.mcp_api_key.get_secret_value()}) as client:
            response=await client.post(ctx.settings.dev_tools_mcp_url,json={'jsonrpc':'2.0','id':1,'method':'tools/call',
                'params':{'name':'read_file','arguments':args}})
            assert response.status_code==403 and response.json()['error']['code']=='CONTEXT_REQUIRED'
        function=ctx.app.state.dev_tools_mcp._tool_manager._tools['read_file'].fn
        with pytest.raises(ToolError,match='CONTEXT_REQUIRED'):
            await function(**args)


@pytest.mark.asyncio
async def test_pytest_report_authorization_and_existing_runner_delegation(tool_app, monkeypatch):
    from backend.core import test_context, test_runner
    from backend.agents.test_gen.state import ExecutionResult
    ctx, report_id = tool_app, uuid4()
    calls = []
    monkeypatch.setattr(test_context, 'verified_artifact', lambda *a: (Path('.'), {
        'repository': str(ctx.repo), 'commit': ctx.commit}))
    def execute(identity, *, context, profile, cancel):
        calls.append((identity, context.user_id, profile))
        return ExecutionResult(execution_status='passed', exit_code=0,
                               counts={'passed':1, 'failed':0, 'errors':0, 'skipped':0})
    monkeypatch.setattr(test_runner, 'run_pytest', execute)
    async with ctx.app.router.lifespan_context(ctx.app):
        trusted = ctx.trusted.model_copy(update={'request_id':report_id})
        with pytest.raises(Exception):
            await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings,
                httpx_client_factory=ctx.factory, context=trusted, agent_type='test_gen')
        assert not calls
        ctx.state.report = SimpleNamespace(id=report_id, user_id=ctx.user, status='processing', session_id=trusted.session_id, repo_id=ctx.repo, task_type='test_gen',
                                         input={'payload': {'commit': ctx.commit, 'path': 'accounts.py', 'expected_behavior': 'controlled'}})
        result = await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings,
                                     httpx_client_factory=ctx.factory, context=trusted, agent_type='test_gen')
        assert result.execution_status == 'passed' and calls == [(report_id, ctx.user, 'python311-basic')]
        assert 'reports.user_id =' in ctx.state.calls[-1] and 'reports.status =' in ctx.state.calls[-1]
        ctx.state.report.input['payload']['commit'] = 'b' * 40
        with pytest.raises(Exception):
            await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings,
                                httpx_client_factory=ctx.factory, context=trusted, agent_type='test_gen')
        assert len(calls) == 1


def test_read_output_budget_and_missing_fixed_commit(tool_app, monkeypatch):
    ctx = tool_app
    monkeypatch.setattr(server.GitRepository, 'read_blob', lambda *a: 'x' * 32769)
    request = server.ReadFile(repo_id=ctx.repo, commit=ctx.commit, path='accounts.py', end_line=1)
    with pytest.raises(Exception) as error:
        server.read_local(ctx.settings, ctx.user, request)
    assert error.value.code == 'OUTPUT_LIMIT'
    with pytest.raises(Exception):
        server.read_local(ctx.settings, ctx.user, request.model_copy(update={'commit': 'b' * 40}))


@pytest.mark.asyncio
async def test_pytest_cancel_signals_worker_and_waits_for_cleanup(tool_app, monkeypatch):
    import threading
    from backend.core import test_context, test_runner
    from backend.agents.test_gen.state import ExecutionResult
    ctx, report_id = tool_app, uuid4()
    entered, cleaned = threading.Event(), threading.Event()
    trusted = ctx.trusted.model_copy(update={'request_id':report_id})
    ctx.state.report = SimpleNamespace(id=report_id, user_id=ctx.user, status='processing', session_id=trusted.session_id, repo_id=ctx.repo, task_type='test_gen',
                                      input={'payload': {'commit': ctx.commit, 'path': 'accounts.py', 'expected_behavior': 'controlled'}})
    monkeypatch.setattr(test_context, 'verified_artifact', lambda *a: (Path('.'), {
        'repository': str(ctx.repo), 'commit': ctx.commit}))
    def execute(*args, cancel, **kwargs):
        entered.set()
        assert cancel.wait(5)
        cleaned.set()
        return ExecutionResult(execution_status='environment_error')
    monkeypatch.setattr(test_runner, 'run_pytest', execute)
    function = ctx.app.state.dev_tools_mcp._tool_manager._tools['run_pytest'].fn
    token = server._caller.set((trusted, 'test_gen'))
    try:
        job = asyncio.create_task(function(report_id))
    finally:
        server._caller.reset(token)
    while not entered.is_set():
        await asyncio.sleep(.01)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert cleaned.is_set()
