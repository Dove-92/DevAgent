"""Offline regression for concrete V1 issues; no live model or repository writes."""
import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from backend.agents.contracts import ExecutionContext
from backend.agents.code_review import nodes as review
from backend.agents.code_review.graph import run_review
from backend.agents.code_review.state import ReviewInput
from backend.agents.bug_locator import nodes as bug
from backend.core.code_loader import make_chunk
from backend.core.test_context import validate_tests


@pytest.mark.asyncio
@pytest.mark.parametrize('setup_fails', [False, True])
async def test_cancellation_joins_cold_setup_before_resource_cleanup(setup_fails):
    from backend.core.resources import prepare_llm
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def setup():
        entered.set()
        assert release.wait(3)
        finished.set()
        if setup_fails:
            raise RuntimeError('controlled setup failure password=hidden-setup-password')
        return object()
    job = asyncio.create_task(prepare_llm(setup))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        job.cancel()
        await asyncio.sleep(0)
        assert not job.done(), 'Client cleanup must wait until cold setup has finished'
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert finished.is_set()


@pytest.mark.asyncio
async def test_cold_adapter_setup_does_not_block_health_http(monkeypatch):
    from backend.config import get_settings
    from backend.main import create_app
    entered, release = threading.Event(), threading.Event()
    class Model:
        async def ainvoke(self, messages):
            return {'findings': []}
    def slow_setup():
        entered.set()
        assert release.wait(3), 'Adapter setup blocked the event loop'
        return Model()
    monkeypatch.setattr(review, 'get_review_model', slow_setup)
    ctx = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    patch = Path('examples/diffs/sql_injection.diff').read_text(encoding='utf-8')
    task = asyncio.create_task(run_review(ReviewInput(patch=patch), context=ctx))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(get_settings())), base_url='http://test') as client:
            response = await asyncio.wait_for(client.get('/livez'), .5)
        assert response.status_code == 200 and not task.done()
    finally:
        release.set()
        result = await task
    assert result.status == 'done'


def test_review_suggestions_are_not_counted_as_defects():
    from time import perf_counter
    from backend.core.diff_parser import parse_unified_diff
    patch = Path('examples/diffs/sql_injection.diff').read_text(encoding='utf-8')
    parsed = parse_unified_diff(patch)
    evidence = next(row.text for row in parsed.files[0].hunks[0].lines if row.kind == 'add')
    base = dict(category='sql_injection', severity='high', kind='defect', condition='Untrusted input reaches SQL.',
                evidence=evidence, suggestion='Bind parameters.', location=dict(kind='diff', patch_hash=parsed.patch_hash,
                file_path='app/users.py', side='RIGHT', start_line=2, end_line=2))
    dimensions = [dict(dimension=d, status='done', findings=[], attempts=1, elapsed_ms=1) for d in ('defects','security','style')]
    dimensions[1]['findings'] = [base]
    dimensions[2]['findings'] = [{**base, 'kind':'defect', 'category':'readability', 'severity':'low', 'condition':'Simplify formatting.'}]
    state = dict(parsed_diff=parsed.model_dump(), dimension_results=dimensions, warnings=[], started_at=perf_counter())
    state.update(review.validate_findings_node(state))
    result = review.aggregate_node(state)['result']
    assert result['status'] == 'done'
    assert sorted(f['kind'] for f in result['data']['findings']) == ['defect','suggestion']
    assert '1 项缺陷/风险' in result['content'] and '1 项改进建议' in result['content']


@pytest.mark.parametrize('body', [
    'f(1)\n    assert True',
    'f(1)\n    unrelated = 1\n    assert unrelated == 1',
    'assert 1 == 1',
    'with pytest.raises((TypeError, AttributeError)):\n        f(None)',
    'with pytest.raises(Exception):\n        f(None)',
    'with pytest.raises(BaseException):\n        f(None)',
    'try:\n        f(1)\n    except:\n        pass\n    assert f(2) == 2',
    'try:\n        f(1)\n    except Exception:\n        pass\n    assert f(2) == 2',
    'pytest.skip("avoid validation")\n    assert f(1) == 1',
    'pytest.xfail("avoid validation")\n    assert f(1) == 1',
    'f(1)\n    with pytest.raises(ValueError):\n        raise ValueError()'
])
def test_weak_generated_tests_are_rejected(body):
    code = 'import pytest\nfrom sample import f\ndef test_case():\n    ' + body + '\n'
    # Keep a genuine assertion in another test, so file-level checks alone cannot pass it.
    code += 'def test_control():\n    assert f(1) == 1\n'
    assert validate_tests(code, 'sample') is not None


@pytest.mark.parametrize('body', [
    'assert f(1) == 1',
    'result = f(1)\n    actual = result + 1\n    assert actual == 2',
    'with pytest.raises(TypeError):\n        f(None)'
])
def test_specific_observable_tests_remain_valid(body):
    code = 'import pytest\nfrom sample import f\ndef test_case():\n    ' + body + '\n'
    code += 'def test_normal():\n    assert f(1) == 1\n'
    assert validate_tests(code, 'sample') is None


def test_importing_the_selected_symbol_does_not_allow_testing_a_different_function():
    code = 'from sample import wanted, other\ndef test_other():\n    assert other(1) == 1\n'
    assert validate_tests(code, 'sample', 'wanted') is not None
    assert validate_tests(code.replace('other(1)', 'wanted(1)'), 'sample', 'wanted') is None


def test_same_evidence_candidates_merge_and_prefer_runtime_frame():
    repo, commit = uuid4(), 'a' * 40
    frame = make_chunk(repo, commit, 'encoding.py', 'bytes_to_int', 5, 6, 'def bytes_to_int(x):\n    return unpack(x)')
    supporting = make_chunk(repo, commit, 'encoding.py', '<module>', 1, 2, 'unpack = Struct(">Q").unpack\n')
    draft = bug.DiagnosisDraft(sufficient=True, limitations=[], candidates=[
        dict(location_id=2, evidence_ids=[2,1], reason='The buffer violates the unpack contract.',
             suggested_fix='Truncate bytes to eight.', uncertainty='Caller input was not verified.'),
        dict(location_id=1, evidence_ids=[1,2], reason='Padding does not shorten an overlong buffer.',
             suggested_fix='Switch to unpack_from.', uncertainty='Caller contract is missing.')])
    result = bug.validate_diagnosis(draft, [frame.source.model_dump(), supporting.source.model_dump()], repo, commit, [frame.source.model_dump()])
    assert len(result) == 1 and result[0]['location']['symbol'] == 'bytes_to_int'
    assert 'Padding' in result[0]['reason'] and 'buffer violates' in result[0]['reason']
    assert '调用方' in result[0]['suggested_fix'] and 'Truncate' not in result[0]['suggested_fix']
    assert 'unpack_from' not in result[0]['suggested_fix']
    assert len(result[0]['evidence_refs']) == 2 and 'Caller' in result[0]['uncertainty']


def test_distinct_source_evidence_is_not_deduplicated_away():
    repo, commit = uuid4(), 'b' * 40
    chunks = [make_chunk(repo, commit, 'a.py', name, i, i, f'{name}()') for i,name in enumerate(('f','g'),1)]
    draft = bug.DiagnosisDraft(sufficient=True, limitations=[], candidates=[
        dict(location_id=i, evidence_ids=[i], reason=f'Different cause {i}', suggested_fix='Investigate input.', uncertainty='Input unknown.')
        for i in (1,2)])
    result = bug.validate_diagnosis(draft, [c.source.model_dump() for c in chunks], repo, commit)
    assert len(result) == 2
