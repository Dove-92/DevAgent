"""New Agent/MCP boundary checks only; model inference and Docker are not used here."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.test_mcp import tool_app, config
from backend.agents.contracts import ExecutionContext
from backend.core.code_loader import make_chunk
from backend.mcp.client import call_mcp_tool
from backend.mcp import agent_tools


@pytest.mark.asyncio
async def test_agent_identity_and_readonly_allowlist_over_real_protocol(tool_app):
    ctx = tool_app
    trusted = ExecutionContext(user_id=ctx.user, session_id=uuid4(), request_id=uuid4(), use_mcp=True)
    args = {'repo_id': str(ctx.repo), 'commit': ctx.commit, 'path': 'accounts.py', 'end_line': 1}
    async with ctx.app.router.lifespan_context(ctx.app):
        value = await call_mcp_tool('read_file', args, settings=ctx.settings, httpx_client_factory=ctx.factory,
                                   context=trusted, agent_type='bug_locator')
        assert value.source.repository == ctx.repo
        with pytest.raises(Exception):
            await call_mcp_tool('read_file', args, settings=ctx.settings, httpx_client_factory=ctx.factory,
                context=trusted.model_copy(update={'user_id': uuid4()}), agent_type='bug_locator')
        with pytest.raises(ValueError, match='not allowed'):
            await call_mcp_tool('run_pytest', {'report_id': str(trusted.request_id)}, settings=ctx.settings,
                                context=trusted, agent_type='repo_qa')
        with pytest.raises(ValueError, match='current report'):
            await call_mcp_tool('run_pytest', {'report_id': str(uuid4())}, settings=ctx.settings,
                                context=trusted, agent_type='test_gen')


@pytest.mark.asyncio
async def test_mcp_selected_source_hash_mismatch_is_rejected(tool_app, monkeypatch):
    ctx = tool_app
    trusted = ExecutionContext(user_id=ctx.user, session_id=uuid4(), request_id=uuid4(), use_mcp=True)
    async def call(name, arguments, **kwargs):
        return await call_mcp_tool(name, arguments, settings=ctx.settings, httpx_client_factory=ctx.factory, **kwargs)
    monkeypatch.setattr(agent_tools, 'call_mcp_tool', call)
    value = (ctx.root / 'accounts.py').read_text(encoding='utf-8').split('\n')[0]
    source = make_chunk(ctx.repo, ctx.commit, 'accounts.py', '<range>', 1, 1, value).source
    async with ctx.app.router.lifespan_context(ctx.app):
        await agent_tools.verify_sources([source], context=trusted, agent_type='repo_qa')
        with pytest.raises(Exception) as error:
            await agent_tools.verify_sources([source.model_copy(update={'content_hash': '0' * 64})],
                                             context=trusted, agent_type='bug_locator')
        assert error.value.code == 'INVALID_SOURCE'


@pytest.mark.asyncio
async def test_testgen_transport_failure_remains_unverified_without_local_retry(monkeypatch):
    from backend.agents.test_gen.nodes import execute_tests_node
    from backend.core.exceptions import DevAgentBaseError
    from backend.mcp import client
    calls = []
    async def fail(*args, **kwargs):
        calls.append(args[0])
        raise DevAgentBaseError('Controlled MCP timeout')
    monkeypatch.setattr(client, 'call_mcp_tool', fail)
    trusted = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4(), use_mcp=True)
    result = await execute_tests_node({'input': {'profile': 'python311-basic'}}, SimpleNamespace(context=trusted))
    assert result['execution']['execution_status'] == 'unverified' and calls == ['run_pytest']


@pytest.mark.asyncio
async def test_workflow_report_authorization_requires_current_testgen_context(tool_app, monkeypatch):
    from backend.core import test_context, test_runner
    from backend.agents.test_gen.state import ExecutionResult
    ctx = tool_app
    trusted = ExecutionContext(user_id=ctx.user, session_id=uuid4(), request_id=uuid4(), use_mcp=True)
    target = {'commit': ctx.commit, 'path': 'accounts.py', 'expected_behavior': 'controlled'}
    calls = []
    monkeypatch.setattr(test_context, 'verified_artifact', lambda *a: (ctx.root, {
        'repository': str(ctx.repo), 'commit': ctx.commit}))
    def run(*args, **kwargs):
        calls.append('runner')
        return ExecutionResult(execution_status='unverified')
    monkeypatch.setattr(test_runner, 'run_pytest', run)
    async with ctx.app.router.lifespan_context(ctx.app):
        for kind, payload in [('auto', target), ('review_then_test', {'test_gen': target})]:
            ctx.state.report = SimpleNamespace(id=trusted.request_id, session_id=trusted.session_id,
                repo_id=ctx.repo, task_type='auto', input={'task_type': kind, 'payload': payload})
            await call_mcp_tool('run_pytest', {'report_id': str(trusted.request_id)}, settings=ctx.settings,
                httpx_client_factory=ctx.factory, context=trusted, agent_type='test_gen')
        assert len(calls) == 2
        with pytest.raises(Exception):
            await call_mcp_tool('run_pytest', {'report_id': str(trusted.request_id)}, settings=ctx.settings,
                httpx_client_factory=ctx.factory, context=trusted.model_copy(update={'session_id': uuid4()}), agent_type='test_gen')
        assert len(calls) == 2


def test_mcp_search_hints_use_existing_exact_query_contract(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from backend.agents.repo_qa import nodes as qa
    from backend.agents.repo_qa.state import RepoQAInput
    from backend.core.reranker import RankedDocument
    repo, commit, user, session = uuid4(), 'a' * 40, uuid4(), uuid4()
    chunk = make_chunk(repo, commit, 'a.py', 'f', 1, 2, 'def f():\n    return 1')
    class Catalog:
        settings = SimpleNamespace(repo_allowed_roots=[tmp_path], rag_relevance_threshold=.75)
        @contextmanager
        def locked(self, *args):
            yield SimpleNamespace(record=SimpleNamespace(index_status='ready', indexed_commit=commit, root_path=str(tmp_path)))
        def close(self): pass
    class Store:
        def hybrid_search(self, *args): return []
        def exact_candidates(self, *args, path=None, symbol=None):
            assert path == 'a.py' and symbol is None
            return [chunk]
        def close(self): pass
    monkeypatch.setattr(qa, 'get_catalog', Catalog)
    monkeypatch.setattr(qa, 'KnowledgeBaseClient', Store)
    monkeypatch.setattr(qa, 'GitRepository', lambda *a: SimpleNamespace(ensure_unchanged=lambda c:None, files=lambda c:{}))
    monkeypatch.setattr(qa, 'verify_chunk', lambda *a: None)
    monkeypatch.setattr(qa.BGEMEmbedder, 'get_instance', lambda: SimpleNamespace(encode_query=lambda q:([], {})))
    monkeypatch.setattr(qa.BGEReranker, 'get_instance', lambda: SimpleNamespace(
        rerank_with_confidence=lambda *a, **kw:([RankedDocument(chunk, .9, False)], .9)))
    result = qa.prepare_retrieval(RepoQAInput(repo_id=repo, session_id=session, question='Explain this function'),
        ExecutionContext(user_id=user, session_id=session, request_id=uuid4()), [chunk.source])
    assert result['selected_sources'][0]['symbol'] == 'f' and result['retrieval_metadata']['candidates'] == 1
