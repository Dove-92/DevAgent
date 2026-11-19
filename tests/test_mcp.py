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
from scripts.prepare_demo_repository import prepare_demo_repository


@pytest.fixture
def tool_app(config, tmp_path, monkeypatch):
    user, repo = uuid4(), uuid4()
    root = prepare_demo_repository(tmp_path / 'repos')
    config = config.model_copy(update={'repo_allowed_roots': (tmp_path / 'repos',)})
    git = GitRepository(root, config.repo_allowed_roots)
    commit = git.clean_head()
    state = SimpleNamespace(users=[user], report=None, calls=[])
    class Catalog:
        def __init__(self, settings):
            pass
        @contextmanager
        def locked(self, repo_id, owner):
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
            return state.report
        async def aclose(self):
            pass
    app = create_app(config)
    app.state.database = DB()
    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 headers=headers, timeout=timeout, auth=auth, trust_env=False)
    return SimpleNamespace(app=app, settings=config, state=state, factory=factory,
                           user=user, repo=repo, commit=commit, root=root)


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
            'path': 'accounts.py', 'end_line': 14}, settings=ctx.settings, httpx_client_factory=ctx.factory)
        assert result.source.commit == ctx.commit and result.source.file_path == 'accounts.py'
        assert 'class AccountStore' in result.content
        from hashlib import sha256
        assert result.source.content_hash == sha256(result.content.encode()).hexdigest()
        result = await call_mcp_tool('search_code', {'repo_id': str(ctx.repo), 'commit': ctx.commit,
            'query': 'def create', 'limit': 2}, settings=ctx.settings, httpx_client_factory=ctx.factory)
        assert result.items and all(item.source.commit == ctx.commit for item in result.items)
        result = await call_mcp_tool('search_code', {'repo_id':str(ctx.repo), 'commit':ctx.commit,
            'query': '.*'}, settings=ctx.settings, httpx_client_factory=ctx.factory)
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
            for name, args, expected in [('shell', {}, 403),
                ('read_file', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'path': '../secret.py', 'end_line': 1}, 422),
                ('read_file', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'path': 'accounts.py', 'end_line': 301}, 422),
                ('search_code', {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'query': 'x', 'command': 'whoami'}, 422),
                ('run_pytest', {'report_id': str(uuid4()), 'profile': 'arbitrary'}, 422)]:
                reply = await client.post(url, headers=headers, json={'jsonrpc':'2.0', 'id':1,
                    'method':'tools/call', 'params':{'name':name,'arguments':args}})
                assert reply.status_code == expected
                assert key not in reply.text
            assert (await client.post(url, headers=headers, content=b'x' * (1024*1024+1))).status_code == 413


@pytest.mark.asyncio
async def test_identity_and_repository_errors_are_tool_errors(tool_app):
    ctx = tool_app
    async with ctx.app.router.lifespan_context(ctx.app):
        for users, repo in [([], ctx.repo), ([ctx.user, uuid4()], ctx.repo), ([ctx.user], uuid4())]:
            ctx.state.users = users
            with pytest.raises(Exception, match='Local MCP call failed'):
                await call_mcp_tool('read_file', {'repo_id':str(repo), 'commit':ctx.commit, 'path':'accounts.py',
                    'end_line':1}, settings=ctx.settings, httpx_client_factory=ctx.factory)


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
        with pytest.raises(Exception):
            await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings, httpx_client_factory=ctx.factory)
        assert not calls
        ctx.state.report = SimpleNamespace(id=report_id, session_id=uuid4(), repo_id=ctx.repo, task_type='test_gen',
                                         input={'payload': {'commit': ctx.commit, 'path': 'accounts.py', 'expected_behavior': 'controlled'}})
        result = await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings,
                                     httpx_client_factory=ctx.factory)
        assert result.execution_status == 'passed' and calls == [(report_id, ctx.user, 'python311-basic')]
        assert 'reports.user_id =' in ctx.state.calls[-1] and 'reports.status =' in ctx.state.calls[-1]
        ctx.state.report.input['payload']['commit'] = 'b' * 40
        with pytest.raises(Exception):
            await call_mcp_tool('run_pytest', {'report_id':str(report_id)}, settings=ctx.settings,
                                httpx_client_factory=ctx.factory)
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
    ctx.state.report = SimpleNamespace(id=report_id, session_id=uuid4(), repo_id=ctx.repo, task_type='test_gen',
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
    job = asyncio.create_task(function(report_id))
    while not entered.is_set():
        await asyncio.sleep(.01)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert cleaned.is_set()
