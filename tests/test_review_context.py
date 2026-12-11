"""Offline contract/security regressions; model doubles here are not live evidence."""
import asyncio
import hashlib
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents.code_review import context as source_context, nodes
from backend.agents.code_review.graph import run_review
from backend.agents.code_review.state import ReviewInput
from backend.agents.contracts import ExecutionContext
from backend.core.code_loader import make_chunk
from backend.core.diff_parser import parse_unified_diff
from backend.core.repo_access import failure

SHA = 'a' * 40
SOURCE = '''from datetime import datetime
import os

def unrelated(value):
    return os.system(value)

class Clock:
    def convert(self, value):
        return datetime.fromtimestamp(value)

    def load(self, value):
        try:
            return self.convert(value)
        except ValueError:
            return None
'''
PATCH = '''diff --git a/clock.py b/clock.py
--- a/clock.py
+++ b/clock.py
@@ -11,5 +11,5 @@
     def load(self, value):
         try:
-            return value
+            return self.convert(value)
         except ValueError:
             return None
'''


def trusted(**updates):
    return ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4(), **updates)


@pytest.fixture
def source_setup(monkeypatch, tmp_path,legacy_snapshot_catalog):
    identity = uuid4()
    ctx = trusted()
    settings = SimpleNamespace(repo_allowed_roots=(tmp_path,))
    state = SimpleNamespace(content=SOURCE, head=SHA, calls=[], owner=ctx.user_id)
    class Catalog:
        def __init__(self, config):
            assert config is settings
        @contextmanager
        def read_locked(self, repo, user):
            state.calls.append(('authorize', repo, user))
            if repo != identity or user != state.owner:
                raise failure('REPOSITORY_NOT_FOUND', 'Not owned.')
            yield SimpleNamespace(record=SimpleNamespace(root_path=str(tmp_path)))
        def close(self):
            state.calls.append(('close',))
    class Git:
        def __init__(self, root, allowed):
            assert root == tmp_path and allowed == settings.repo_allowed_roots
        def ensure_unchanged(self, commit):
            if commit != state.head:
                raise failure('REPOSITORY_CHANGED', 'Wrong fixed commit.')
        def files(self, commit):
            return {'clock.py': 'b' * 40}
        def read_blob(self, blob):
            state.calls.append(('read', blob))
            return state.content
    monkeypatch.setattr(source_context, 'RepositoryCatalog', Catalog)
    monkeypatch.setattr(source_context, 'GitRepository', Git)
    return SimpleNamespace(repo=identity, context=ctx, settings=settings, state=state,
        request=ReviewInput(repo_id=identity, patch=PATCH, context_commit=SHA))


def test_context_requires_explicit_repository_patch_and_complete_sha():
    assert ReviewInput(patch=PATCH).context_commit is None
    for values in ({'patch':PATCH, 'context_commit':SHA},
                   {'repo_id':uuid4(), 'patch':PATCH, 'context_commit':'HEAD'},
                   {'repo_id':uuid4(), 'base':'main', 'head':'dev', 'context_commit':SHA}):
        with pytest.raises(ValidationError):
            ReviewInput(**values)


def test_only_direct_same_file_callee_and_its_import_are_selected():
    ranges, warnings = source_context.direct_callee_ranges(SOURCE, {13})
    assert ranges == [(8, 9, 'Clock.convert'), (1, 1, '<imports>')]
    assert not warnings
    selected = '\n'.join('\n'.join(SOURCE.splitlines()[a-1:b]) for a,b,_ in ranges)
    assert 'os.system' not in selected and 'def unrelated' not in selected


@pytest.mark.parametrize('call', ['other.convert(value)', 'unknown(value)', 'self.load(value)'])
def test_unknown_receiver_unresolved_calls_and_recursion_do_not_expand_scope(call):
    content = SOURCE.replace('self.convert(value)', call)
    ranges, warnings = source_context.direct_callee_ranges(content, {13})
    assert ranges == [] and any(w.startswith('SOURCE_CONTEXT_UNRESOLVED:') for w in warnings)


def test_ambiguous_or_shadowed_module_functions_are_not_resolved():
    assert not source_context.direct_callee_ranges('def f(x): return x\ndef g(f): return f(1)\n', {2})[0]
    assert not source_context.direct_callee_ranges('def f(x): return x\ndef f(x): return 0\nf(1)\n', {3})[0]


def test_complete_function_limit_does_not_send_truncated_body():
    content = 'def huge(x):\n' + '    x += 1\n' * 90 + '    return x\nhuge(1)\n'
    ranges, warnings = source_context.direct_callee_ranges(content, {93})
    assert ranges == [] and any('not truncated' in w for w in warnings)


def test_direct_callee_limit_keeps_complete_blocks():
    content = ''.join(f'def f{i}(): return {i}\n' for i in range(6)) + 'def g():\n    return (f0(), f1(), f2(), f3(), f4(), f5())\n'
    ranges, warnings = source_context.direct_callee_ranges(content, {8})
    assert [symbol for _,_,symbol in ranges] == ['f0','f1','f2','f3']
    assert any('extra direct callees' in w for w in warnings)


def test_prepare_uses_authorized_commit_and_exact_new_side(source_setup):
    s = source_setup
    chunks, warnings = source_context.prepare_source_context(s.request, s.context, s.settings)
    assert len(chunks) == 2 and not warnings
    assert s.state.calls[0] == ('authorize', s.repo, s.context.user_id)
    assert all(c.source.repository == s.repo and c.source.commit == SHA and c.source.file_path == 'clock.py' for c in chunks)
    assert all(hashlib.sha256(c.content.encode()).hexdigest() == c.source.content_hash for c in chunks)
    assert not any('os.system' in c.content for c in chunks)
    assert s.state.calls[-1] == ('close',)


def test_real_git_path_allowlist_still_applies_to_optional_context(source_setup, monkeypatch, tmp_path):
    from backend.core.repo_access import GitRepository
    s = source_setup
    s.settings.repo_allowed_roots = (tmp_path / 'allowed',)
    monkeypatch.setattr(source_context, 'GitRepository', GitRepository)
    with pytest.raises(Exception) as error:
        source_context.prepare_source_context(s.request, s.context, s.settings)
    assert error.value.code == 'PATH_DENIED'


def test_source_byte_budget_omits_whole_blocks_and_their_imports(source_setup, monkeypatch):
    monkeypatch.setattr(source_context, 'MAX_SOURCE_BYTES', 1)
    s = source_setup
    chunks, warnings = source_context.prepare_source_context(s.request, s.context, s.settings)
    assert chunks == [] and any('complete source blocks' in w for w in warnings)


@pytest.mark.parametrize('invalid', ['user', 'commit', 'diff'])
def test_authorization_commit_or_source_mismatch_stops_context(source_setup, invalid):
    s = source_setup
    if invalid == 'user': s.state.owner = uuid4()
    if invalid == 'commit': s.state.head = 'c' * 40
    if invalid == 'diff': s.state.content = SOURCE.replace('self.convert(value)', 'self.convert(0)')
    with pytest.raises(Exception) as error:
        source_context.prepare_source_context(s.request, s.context, s.settings)
    assert error.value.code == {'user':'REPOSITORY_NOT_FOUND', 'commit':'REPOSITORY_CHANGED', 'diff':'DIFF_COMMIT_MISMATCH'}[invalid]
    assert s.state.calls[-1] == ('close',)


@pytest.mark.asyncio
async def test_opt_out_never_reads_source_or_calls_tools(monkeypatch):
    def forbidden(*a): raise AssertionError('Diff-only must not read repositories')
    monkeypatch.setattr(source_context, 'prepare_source_context', forbidden)
    state = {'input':ReviewInput(repo_id=uuid4(), patch=PATCH).model_dump(mode='json'), 'warnings':[]}
    state.update(nodes.parse_diff_node(state))
    result = await nodes.load_review_context_node(state, SimpleNamespace(context=trusted(use_mcp=True)))
    assert 'context_sources' not in result and '不含完整仓库' in result['context_blocks'][0]['text']


@pytest.mark.asyncio
@pytest.mark.parametrize('tamper', [False, True])
async def test_mcp_verifies_selected_ranges_and_hashes_before_model(source_setup, monkeypatch, tamper):
    from backend.mcp import agent_tools
    from backend.mcp.dev_tools_server import FileResult
    s = source_setup
    monkeypatch.setattr(nodes, 'get_settings', lambda: s.settings)
    calls = []
    async def read(name, args, *, context, agent_type):
        calls.append((name,args,context,agent_type))
        content = '\n'.join(SOURCE.splitlines()[args['start_line']-1:args['end_line']])
        result = make_chunk(s.repo,SHA,'clock.py','<range>',args['start_line'],args['end_line'],content)
        return FileResult(content=content + ('tamper' if tamper else ''), source=result.source, truncated=False)
    monkeypatch.setattr(agent_tools, 'call_mcp_tool', read)
    state = {'input':s.request.model_dump(mode='json'), 'warnings':[]}
    state.update(nodes.parse_diff_node(state))
    runtime = SimpleNamespace(context=s.context.model_copy(update={'use_mcp':True}))
    if tamper:
        with pytest.raises(Exception) as error:
            await nodes.load_review_context_node(state, runtime)
        assert error.value.code == 'INVALID_SOURCE'
    else:
        result = await nodes.load_review_context_node(state, runtime)
        assert len(result['context_sources']) == 2
        assert all(name == 'read_file' and who.user_id == s.context.user_id and agent == 'code_review'
                   and args['repo_id'] == str(s.repo) and args['commit'] == SHA for name,args,who,agent in calls)


@pytest.mark.asyncio
async def test_context_budget_rejects_without_truncation(source_setup, monkeypatch):
    s = source_setup
    monkeypatch.setattr(nodes, 'get_settings', lambda:s.settings)
    monkeypatch.setattr(nodes, 'MAX_CONTEXT_BYTES', 1)
    state = {'input':s.request.model_dump(mode='json'), 'warnings':[]}
    state.update(nodes.parse_diff_node(state))
    with pytest.raises(Exception):
        await nodes.load_review_context_node(state, SimpleNamespace(context=s.context))


@pytest.mark.asyncio
async def test_context_enabled_graph_keeps_three_way_gather_and_diff_only_locations(source_setup, monkeypatch):
    s = source_setup
    monkeypatch.setattr(nodes, 'get_settings', lambda:SimpleNamespace(**vars(s.settings), llm_timeout_seconds=2))
    # The test catalog accepts its exact settings object; the injected selector preserves real selection checks.
    monkeypatch.setattr(source_context, 'prepare_source_context', lambda request, ctx, config: (
        [make_chunk(s.repo,SHA,'clock.py','Clock.convert',8,9,'\n'.join(SOURCE.splitlines()[7:9]))], []))
    entered = asyncio.Event()
    active = peak = 0
    prompts = []
    class Model:
        async def ainvoke(self, messages):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            prompts.append(messages[1].content)
            if active == 3: entered.set()
            try:
                await asyncio.wait_for(entered.wait(),1)
                return {'findings':[]}
            finally:
                active -= 1
    monkeypatch.setattr(nodes, 'get_review_model', Model)
    result = await run_review(s.request, context=s.context)
    assert result.status == 'done' and peak == 3 and len(prompts) == 3
    assert all('datetime.fromtimestamp' in p and 'os.system' not in p for p in prompts)
    assert result.data.findings == [] and len(result.data.context_sources) == 1
    assert not any(w.startswith('DIFF_ONLY:') for w in result.warnings)


def test_frozen_pr296_input_still_has_the_original_missing_handler():
    patch = Path('evaluation/datasets/oss_python_v1/sources/pr296.diff').read_text(encoding='utf-8')
    assert hashlib.sha256(patch.encode()).hexdigest() == '5b58db2921d48a5b67bb221ce0e3abb7c1725d5b881c5b197296e68a4cf2be43'
    parsed = parse_unified_diff(patch)
    file = next(f for f in parsed.files if f.new_path == 'src/itsdangerous/timed.py')
    assert any(r.new_line == 129 and r.text.strip() == 'except (ValueError, OSError) as exc:' for h in file.hunks for r in h.lines)
    assert 'datetime.fromtimestamp' not in patch and 'OverflowError' not in patch
    finding = dict(kind='defect', category='error_handling', severity='medium',
        location=dict(kind='diff',patch_hash=parsed.patch_hash,file_path=file.new_path,side='RIGHT',start_line=129,end_line=129),
        condition='Platform overflow can escape.', evidence='                except (ValueError, OSError) as exc:',
        suggestion='Cover the conversion exception contract.')
    dimensions = [dict(dimension=d,status='done',attempts=1,elapsed_ms=1,findings=[finding] if d=='defects' else [])
                  for d in ('defects','security','style')]
    state = {'parsed_diff':parsed.model_dump(mode='json'),'dimension_results':dimensions,'warnings':[]}
    assert len(nodes.validate_findings_node(state)['dimension_results'][0]['findings']) == 1
    finding['location'].update(start_line=47,end_line=47)
    finding['evidence'] = '        return datetime.fromtimestamp(ts, tz=timezone.utc)'
    assert nodes.validate_findings_node(state)['dimension_results'][0]['status'] == 'partial'


def test_missing_context_commit_is_explicit_diff_only_not_an_implicit_head_read():
    value = ReviewInput(repo_id=uuid4(), patch=PATCH)
    assert value.context_commit is None


def test_nonexistent_sha_stops_before_blob_read(source_setup):
    s = source_setup
    request = s.request.model_copy(update={'context_commit':'0' * 40})
    with pytest.raises(Exception) as error:
        source_context.prepare_source_context(request, s.context, s.settings)
    assert error.value.code == 'REPOSITORY_CHANGED'
    assert not any(call[0] == 'read' for call in s.state.calls)


@pytest.mark.parametrize('problem', ['absent', 'unreadable'])
def test_missing_or_unreadable_source_fails_without_inventing_context(source_setup, monkeypatch, problem):
    s = source_setup
    if problem == 'absent':
        monkeypatch.setattr(source_context.GitRepository, 'files', lambda self, commit:{})
    else:
        def fail(self, blob):
            raise failure('GIT_UNAVAILABLE', 'Controlled source read failure.')
        monkeypatch.setattr(source_context.GitRepository, 'read_blob', fail)
    with pytest.raises(Exception) as error:
        source_context.prepare_source_context(s.request, s.context, s.settings)
    assert error.value.code == ('DIFF_COMMIT_MISMATCH' if problem == 'absent' else 'GIT_UNAVAILABLE')
    assert s.state.calls[-1] == ('close',)


def test_unparseable_source_is_reported_not_guessed():
    ranges, warnings = source_context.direct_callee_ranges('def broken(:\n    helper()\n', {2})
    assert ranges == [] and any(w.startswith('SOURCE_CONTEXT_SYNTAX:') for w in warnings)


@pytest.mark.asyncio
async def test_mcp_context_failure_is_logged_as_failure_before_review(source_setup, monkeypatch):
    from backend.mcp import agent_tools
    s = source_setup
    monkeypatch.setattr(nodes, 'get_settings', lambda:s.settings)
    async def unavailable(*a, **kw):
        raise failure('LOCAL_TOOL_FAILED', 'Controlled MCP transport failure.')
    def forbidden():
        raise AssertionError('Model must not run with unverified source context')
    monkeypatch.setattr(agent_tools, 'call_mcp_tool', unavailable)
    monkeypatch.setattr(nodes, 'get_review_model', forbidden)
    result = await run_review(s.request, context=s.context.model_copy(update={'use_mcp':True}))
    assert result.status == 'failed' and result.error.code == 'LOCAL_TOOL_FAILED'
    assert result.data is None


@pytest.mark.asyncio
async def test_path_traversal_stops_before_model(source_setup, monkeypatch):
    s = source_setup
    def forbidden():
        raise AssertionError('Unsafe diff must not reach a model')
    monkeypatch.setattr(nodes, 'get_review_model', forbidden)
    request = s.request.model_copy(update={'patch':PATCH.replace('clock.py','../clock.py')})
    result = await run_review(request, context=s.context)
    assert result.status == 'failed' and result.error.code == 'FILE_PARSE_FAILED'
    assert not s.state.calls


@pytest.mark.asyncio
async def test_unresolved_context_keeps_diff_only_prompt_and_explicit_warning(source_setup, monkeypatch):
    s = source_setup
    s.state.content = SOURCE.replace('self.convert(value)', 'other.convert(value)')
    request = s.request.model_copy(update={'patch':PATCH.replace('self.convert(value)', 'other.convert(value)')})
    monkeypatch.setattr(nodes, 'get_settings', lambda:s.settings)
    state = {'input':request.model_dump(mode='json'), 'warnings':[]}
    state.update(nodes.parse_diff_node(state))
    result = await nodes.load_review_context_node(state, SimpleNamespace(context=s.context))
    assert result['context_sources'] == []
    assert any(w.startswith('SOURCE_CONTEXT_UNRESOLVED:') for w in result['warnings'])
    assert any(w.startswith('SOURCE_CONTEXT_EMPTY:') for w in result['warnings'])
    text = result['context_blocks'][0]['text']
    assert '仅当前Diff，不含完整仓库' in text and '以下为同Commit已核验' not in text
