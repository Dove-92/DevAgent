import asyncio
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.agents.contracts import ExecutionContext
from backend.agents.repo_qa import nodes
from backend.agents.repo_qa.graph import run_repo_qa
from backend.agents.repo_qa.state import RepoQAInput, RepoQAResponse
from backend.core.code_loader import make_chunk
from backend.core.reranker import RankedDocument
from backend.core.repo_access import failure

REPO, USER, SESSION, COMMIT = uuid4(), uuid4(), uuid4(), "a" * 40
CHUNK = make_chunk(REPO, COMMIT, "accounts.py", "AccountStore.create", 1, 1, "raise ValueError('duplicate')")


@pytest.fixture
def setup(monkeypatch,legacy_snapshot_catalog):
    prepared = {"resolved_commit": COMMIT, "ranked_chunks": [], "context_text": "[来源1] accounts.py\n"+CHUNK.content,
                "selected_sources": [CHUNK.source.model_dump(mode="json")], "evidence_status": "sufficient", "warnings": [],
                "retrieval_metadata": {"commit": COMMIT, "candidates": 2, "reranked": 1, "top_score": .9, "elapsed_ms": 1}}
    calls, checks = [], []
    handler = SimpleNamespace(reply={"answer": "重复用户名触发ValueError。[来源1]", "sufficient": True, "citation_ids": [1]})
    class Model:
        async def ainvoke(self, messages):
            calls.append(messages)
            if isinstance(handler.reply, Exception): raise handler.reply
            return handler.reply(calls) if callable(handler.reply) else deepcopy(handler.reply)
    monkeypatch.setattr(nodes, "prepare_retrieval", lambda request, context: deepcopy(prepared))
    monkeypatch.setattr(nodes, "validate_snapshot", lambda request, context, commit: checks.append((request.repo_id, context.user_id, commit)))
    monkeypatch.setattr(nodes, "get_answer_model", lambda: Model())
    monkeypatch.setattr(nodes, "get_settings", lambda: SimpleNamespace(llm_timeout_seconds=1))
    return prepared, calls, checks, handler


def request(): return RepoQAInput(repo_id=REPO, session_id=SESSION, question="`AccountStore.create` 如何处理重复用户名？")
def context(): return ExecutionContext(user_id=USER, session_id=SESSION, request_id=uuid4())


@pytest.mark.asyncio
async def test_real_graph_emits_only_verified_source_objects(setup):
    prepared, calls, checks, _ = setup
    result = await run_repo_qa(request(), context=context())
    assert result.status == "done" and result.data.sources == [CHUNK.source]
    assert request().question in calls[0][1].content
    assert checks == [(REPO, USER, COMMIT)]
    assert RepoQAResponse.model_validate_json(result.model_dump_json()) == result


@pytest.mark.asyncio
async def test_low_evidence_never_constructs_or_calls_llm(setup):
    prepared, calls, checks, _ = setup
    prepared.update(evidence_status="insufficient", selected_sources=[], context_text="")
    result = await run_repo_qa(request(), context=context())
    assert result.status == "partial" and result.data.sources == [] and not calls
    assert checks


@pytest.mark.asyncio
async def test_model_insufficient_uses_deterministic_refusal_not_ungrounded_draft(setup):
    _, _, _, handler = setup
    handler.reply = {"answer": "invented private implementation", "sufficient": False, "citation_ids": []}
    result = await run_repo_qa(request(), context=context())
    assert result.status == "partial" and "invented" not in result.content and not result.data.sources


@pytest.mark.asyncio
async def test_bad_citation_corrects_once_without_retrieving_again(setup):
    _, calls, checks, handler = setup
    handler.reply = lambda calls: {"answer": "Answer [来源99]" if len(calls) == 1 else "Answer [来源1]",
                                   "sufficient": True, "citation_ids": [99] if len(calls) == 1 else [1]}
    result = await run_repo_qa(request(), context=context())
    assert result.status == "done" and len(calls) == 2 and len(checks) == 1


@pytest.mark.asyncio
async def test_persistent_fake_citation_is_failure_not_sanitized_success(setup):
    _, calls, _, handler = setup
    handler.reply = {"answer": "Answer [来源99]", "sufficient": True, "citation_ids": [99]}
    result = await run_repo_qa(request(), context=context())
    assert result.status == "failed" and result.error.code == "INVALID_CITATION" and len(calls) == 2


@pytest.mark.asyncio
async def test_database_or_retrieval_errors_are_not_insufficient(setup, monkeypatch):
    def unavailable(*args): raise failure("MILVUS_UNAVAILABLE", "private-driver-detail")
    monkeypatch.setattr(nodes, "prepare_retrieval", unavailable)
    result = await run_repo_qa(request(), context=context())
    assert result.status == "failed" and result.error.code == "MILVUS_UNAVAILABLE"
    assert "private-driver" not in result.model_dump_json() and not setup[1]


@pytest.mark.asyncio
async def test_head_or_index_change_while_generating_discards_answer(setup, monkeypatch):
    def changed(*args): raise failure("INDEX_CHANGED", "private-path")
    monkeypatch.setattr(nodes, "validate_snapshot", changed)
    result = await run_repo_qa(request(), context=context())
    assert result.status == "failed" and result.error.code == "INDEX_CHANGED" and result.data is None


@pytest.mark.asyncio
async def test_session_mismatch_fails_before_retrieval(setup):
    ctx = ExecutionContext(user_id=USER, session_id=uuid4(), request_id=uuid4())
    result = await run_repo_qa(request(), context=ctx)
    assert result.error.code == "INVALID_INPUT" and not setup[1] and not setup[2]


def test_numbered_citations_preserve_code_array_indices():
    draft = nodes.AnswerDraft(answer="Use arr[0] as shown [来源1]", sufficient=True, citation_ids=[1])
    assert nodes.validate_citations(draft, [CHUNK.source]) == [CHUNK.source]
    with pytest.raises(Exception): nodes.validate_citations(draft.model_copy(update={"citation_ids": [2]}), [CHUNK.source])


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", [[2], [3, 1]])
async def test_sparse_citation_numbers_match_compacted_response_sources(setup, claimed):
    prepared, _, _, handler = setup
    chunks = [make_chunk(REPO, COMMIT, f"source{n}.py", "f", 1, 1, f"value = {n}") for n in range(1, 4)]
    prepared["selected_sources"] = [c.source.model_dump(mode="json") for c in chunks]
    handler.reply = {"answer": "arr[0] " + " ".join(f"[来源{n}]" for n in claimed),
                     "sufficient": True, "citation_ids": claimed}
    result = await run_repo_qa(request(), context=context())
    ordered = sorted(claimed)
    assert result.status == "done" and result.data.sources == [chunks[n - 1].source for n in ordered]
    assert result.content == "arr[0] " + " ".join(f"[来源{ordered.index(n) + 1}]" for n in claimed)
    assert result.data.answer == result.content


def test_context_is_numbered_complete_and_bounded():
    ranked = [RankedDocument(CHUNK, .9, True)]
    text, refs, warnings = nodes.assemble_context(ranked)
    assert CHUNK.content in text and f"commit={COMMIT}" in text and "L1-L1" in text
    assert refs == [CHUNK.source] and any("PREFIX_WINDOW" in w for w in warnings)


def test_query_hints_are_literal_not_arbitrary_filters():
    assert nodes.extract_query_hints("解释 `accounts.py` 和 `AccountStore.create`") == (["accounts.py"], ["AccountStore.create"])
    with pytest.raises(Exception): nodes.extract_query_hints("read `../secret.py`")
    with pytest.raises(Exception): nodes.extract_query_hints("read `.git/private.md`")
    assert nodes.extract_query_hints('`x" or true`') == ([], [])
    assert nodes.extract_query_hints('`账户.创建`') == ([], ['账户.创建'])
