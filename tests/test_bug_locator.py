"""Offline diagnostic branches; substitutes do not count as model acceptance."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents.contracts import ExecutionContext
from backend.agents.bug_locator import nodes
from backend.agents.bug_locator.graph import run_bug_locator
from backend.agents.bug_locator.state import BugLocatorInput as BugInput
from backend.core.code_loader import chunk_source, make_chunk
from backend.core.repo_access import GitRepository, failure
from backend.core.reranker import RankedDocument
from backend.core.traceback_parser import parse_traceback, resolve_frame_path, sanitize_text
from scripts.prepare_demo_repository import prepare_demo_repository

REPO, COMMIT = uuid4(), "a" * 40
CHUNK = make_chunk(REPO, COMMIT, "a.py", "f", 1, 2, "def f(value):\n    return value['key']")
CAUSE = {"location_id": 1, "evidence_ids": [1], "reason": "Missing key before lookup.",
         "suggested_fix": "Validate presence before lookup.", "uncertainty": "Runtime input has not been inspected."}


def test_multi_frame_chain_targets_final_exception():
    result = parse_traceback('''Traceback (most recent call last):
  File "a.py", line 2, in f
    return value['key']
KeyError: 'key'

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "main.py", line 8, in wrap
    raise ValueError("invalid") from exc
ValueError: invalid
note
NOTE
''')
    assert result["supported"] and result["exception"]["type"] == "ValueError"
    assert len(result["frames"]) == 2 and result["frames"][0]["code_line"] == "return value['key']"
    assert result["frames"][1]["chain"] == 2 and any("CHAINED" in s for s in result["limitations"])


def test_repeated_bare_exception_keeps_the_detailed_message():
    result = parse_traceback("""E       OverflowError: timestamp out of range for platform time_t
/usr/lib/python3.9/site-packages/freezegun/api.py:375: OverflowError""")
    assert result["exception"] == {"type": "OverflowError", "message": "timestamp out of range for platform time_t"}
    assert result["exceptions"] == [{"type": "OverflowError", "message": "timestamp out of range for platform time_t", "chain": 0}]
    assert not any("CHAINED_EXCEPTIONS" in item for item in result["limitations"])


@pytest.mark.parametrize("value,kind", [("2026-11-09 ERROR service: ValueError: invalid value", "ValueError"),
    ("ERROR AttributeError: 'NoneType' object has no attribute 'strip'", "AttributeError"),
    ("Traceback (most recent call last):\nCustomFailure: stop", "CustomFailure")])
def test_log_and_custom_exception_parsing(value, kind):
    assert parse_traceback(value)["exception"]["type"] == kind


@pytest.mark.parametrize("value", ["unstructured status is fine", "ExceptionGroup: two errors",
    "Traceback (most recent call last):\n"+'  File "a.py", line 1, in f\n'*51+"KeyError: x"], ids=["unknown", "group", "frame-limit"])
def test_unparsed_group_or_overflow_does_not_claim_complete_parse(value):
    assert not parse_traceback(value)["supported"]


def test_sensitive_messages_and_absolute_paths_are_not_echoed():
    value = sanitize_text('Authorization: Bearer top-secret\npassword=hidden\nFile C:\\Users\\name\\private.txt and /etc/shadow\nkey=sk-abcdefghijk')
    assert "top-secret" not in value and "hidden" not in value and "sk-abcdefghijk" not in value
    assert "Users" not in value and "/etc/shadow" not in value


def test_known_secrets_cannot_escape_through_type_or_function(monkeypatch):
    from backend.core import logger
    monkeypatch.setattr(logger, "_known_secrets", {"PrivateIdentifier"})
    parsed = parse_traceback('Traceback (most recent call last):\n  File "a.py", line 1, in PrivateIdentifier\nPrivateIdentifier: fail')
    assert parsed["exception"]["type"] == "[REDACTED]" and parsed["frames"][0]["function"] == "unknown"


@pytest.mark.parametrize("raw", ["/elsewhere/app/a.py", "C:/outside/a.py", "../a.py", "<string>", "site-packages/a.py", "//server/share/a.py", "x/../a.py"])
def test_external_or_unsafe_frame_paths_never_become_repo_reads(raw):
    assert resolve_frame_path(raw, Path("C:/allowed/repo"), {"app/a.py": "id"}) is None


def test_unique_relative_suffix_and_windows_root_match_are_lexical():
    files = {"app/a.py": "id"}
    assert resolve_frame_path("a.py", "C:/allowed/repo", files) == "app/a.py"
    assert resolve_frame_path("c:\\ALLOWED\\REPO\\app\\a.py", "C:/allowed/repo", files) == "app/a.py"
    assert resolve_frame_path("a.py", "C:/allowed/repo", {**files, "other/a.py": "id"}) is None


@pytest.fixture
def retrieval_setup(tmp_path, monkeypatch):
    root = prepare_demo_repository(tmp_path / "repos")
    git = GitRepository(root, [tmp_path / "repos"])
    commit = git.clean_head()
    source = git.read_blob(git.files(commit)["accounts.py"])
    line = next(i for i, s in enumerate(source.splitlines(), 1) if "return value.strip" in s)
    trace = f'Traceback (most recent call last):\n  File "accounts.py", line {line}, in normalize_username\n    return value.strip().lower()\nAttributeError: None input'
    request = BugInput(repo_id=REPO, commit=commit, traceback=trace)
    context = ExecutionContext(user_id=uuid4(), session_id=uuid4(), request_id=uuid4())
    chunks, _ = chunk_source(REPO, commit, "accounts.py", source)
    record = SimpleNamespace(root_path=str(root), index_status="ready", indexed_commit=commit)
    flags = []
    class Catalog:
        settings = SimpleNamespace(repo_allowed_roots=[tmp_path/"repos"], rag_relevance_threshold=.75)
        @contextmanager
        def read_locked(self, *a): yield SimpleNamespace(record=record)
        def close(self): flags.append("catalog_closed")
    class Store:
        def hybrid_search(self, *a): flags.append("search"); return [chunks[0]]
        def exact_candidates(self, *a, **kw): return []
        def close(self): flags.append("store_closed")
    monkeypatch.setattr(nodes, "get_catalog", Catalog)
    monkeypatch.setattr(nodes, "KnowledgeBaseClient", Store)
    tokenizer = SimpleNamespace(encode=lambda text, **kw:list(map(ord,text)), decode=lambda ids, **kw:''.join(map(chr,ids)))
    monkeypatch.setattr(nodes.BGEMEmbedder, "get_instance", lambda: SimpleNamespace(tokenizer=tokenizer, encode_query=lambda q: ([1.]*1024, {1:.5})))
    monkeypatch.setattr(nodes.BGEReranker, "get_instance", lambda: SimpleNamespace(_model=SimpleNamespace(tokenizer=tokenizer),
        rerank_with_confidence=lambda q, docs, top_k, batch_size: ([RankedDocument(c,.1,False) for c in docs],.1)))
    return request, context, record, flags, root


def test_verified_frame_precedes_low_score_semantic_context(retrieval_setup):
    request, context, _, flags, _ = retrieval_setup
    result = nodes.prepare_context(request, context, parse_traceback(request.traceback))
    assert result["evidence_status"] == "sufficient" and result["retrieval"]["top_score"] == .1
    assert result["selected_sources"][0]["symbol"] == "normalize_username"
    assert result["frames"][0]["source"]["commit"] == request.commit
    assert "search" in flags and "store_closed" in flags and "catalog_closed" in flags
    assert 'search' in flags and 'models_released' not in flags


@pytest.mark.parametrize("mutation", ["outside", "line", "symbol", "code", "index", "commit"])
def test_missing_path_version_or_index_skips_models(retrieval_setup, mutation):
    request, context, record, flags, _ = retrieval_setup
    if mutation == "outside": request.traceback = request.traceback.replace('"accounts.py"','"C:/outside/accounts.py"')
    if mutation == "line": request.traceback = request.traceback.replace("line 25", "line 99999") if "line 25" in request.traceback else request.traceback.replace("line ","line 999")
    if mutation == "symbol": request.traceback = request.traceback.replace("in normalize_username", "in absent_function")
    if mutation == "code": request.traceback = request.traceback.replace("return value.strip().lower()", "return unrelated()")
    if mutation == "index": record.indexed_commit = "b"*40
    if mutation == "commit": request.commit = "0"*40
    result = nodes.prepare_context(request, context, parse_traceback(request.traceback))
    assert result["evidence_status"] == "insufficient" and not result["selected_sources"]
    assert "search" not in flags and "store_closed" not in flags


def test_foreign_retrieval_sources_fail_and_close_store(retrieval_setup, monkeypatch):
    request, context, _, flags, _ = retrieval_setup
    other = make_chunk(uuid4(), request.commit, "accounts.py", "f", 1, 1, "bad")
    store = SimpleNamespace(hybrid_search=lambda *a:[other], exact_candidates=lambda *a, **kw:[],close=lambda:flags.append("closed"))
    monkeypatch.setattr(nodes, "KnowledgeBaseClient", lambda:store)
    with pytest.raises(Exception) as error: nodes.prepare_context(request, context, parse_traceback(request.traceback))
    assert error.value.code == "INVALID_SOURCE" and "closed" in flags


def test_database_catalog_closes_even_when_vector_client_close_fails(retrieval_setup, monkeypatch):
    request, context, _, flags, _ = retrieval_setup
    def broken_close(): raise RuntimeError("controlled-close-error")
    store = SimpleNamespace(hybrid_search=lambda *a:[], exact_candidates=lambda *a,**kw:[],close=broken_close)
    monkeypatch.setattr(nodes,"KnowledgeBaseClient",lambda:store)
    with pytest.raises(RuntimeError): nodes.prepare_context(request,context,parse_traceback(request.traceback))
    assert "catalog_closed" in flags


@pytest.mark.parametrize("update", [{"location_id":2}, {"evidence_ids":[2]}, {"evidence_ids":[1,1]}, {"location_id":True}, {"evidence_ids":[True]}])
def test_invalid_source_ids_and_types_do_not_become_candidates(update):
    with pytest.raises(Exception):
        draft=nodes.DiagnosisDraft(sufficient=True,candidates=[{**CAUSE,**update}],limitations=[])
        nodes.validate_diagnosis(draft,[CHUNK.source.model_dump(mode="json")],REPO,COMMIT)


def test_frame_anchor_requires_full_source_identity_not_only_content_hash():
    other = make_chunk(REPO, COMMIT, "other.py", "f", 1, 2, CHUNK.content)
    draft = nodes.DiagnosisDraft(sufficient=True,candidates=[CAUSE],limitations=[])
    with pytest.raises(Exception) as error:
        nodes.validate_diagnosis(draft,[other.source.model_dump(mode="json")],REPO,COMMIT,[CHUNK.source.model_dump(mode="json")])
    assert error.value.code == "INVALID_CITATION"


@pytest.fixture
def graph_setup(monkeypatch,legacy_snapshot_catalog):
    context = ExecutionContext(user_id=uuid4(),session_id=uuid4(),request_id=uuid4())
    request = BugInput(repo_id=REPO,session_id=context.session_id,commit=COMMIT,traceback="KeyError: key")
    prepared={"resolved_commit":COMMIT,"commit_source":"provided","head_snapshot":COMMIT,"frames":[],"limitations":[],
        "evidence_status":"sufficient","selected_sources":[CHUNK.source.model_dump(mode="json")],"context_text":"[来源1] "+CHUNK.content,
        "context_blocks":[],"retrieval":{},"index_checked":True}
    reply=SimpleNamespace(value={"sufficient":True,"candidates":[CAUSE],"limitations":[]})
    calls=[]
    class Model:
        async def ainvoke(self,messages):
            calls.append(messages)
            if isinstance(reply.value,Exception):raise reply.value
            return reply.value
    monkeypatch.setattr(nodes,"get_settings",lambda:SimpleNamespace(llm_timeout_seconds=.1,model_dump=lambda:{}))
    monkeypatch.setattr(nodes,"prepare_context",lambda *a:prepared)
    monkeypatch.setattr(nodes,"validate_snapshot",lambda *a:None)
    monkeypatch.setattr(nodes,"get_diagnosis_model",lambda:Model())
    return request,context,prepared,reply,calls


@pytest.mark.asyncio
async def test_graph_returns_canonical_evidence_and_uncertainty(graph_setup):
    request,context,_,_,calls=graph_setup
    result=await run_bug_locator(request,context=context)
    assert result.status=="done" and result.data.candidates[0].location==CHUNK.source
    assert result.data.candidates[0].uncertainty and len(calls)==1


@pytest.mark.asyncio
async def test_insufficient_context_does_not_call_model(graph_setup):
    request,context,prepared,_,calls=graph_setup
    prepared["evidence_status"]="insufficient"
    result=await run_bug_locator(request,context=context)
    assert result.status=="partial" and not result.data.candidates and not calls


@pytest.mark.asyncio
async def test_model_insufficient_stays_partial(graph_setup):
    request,context,_,reply,calls=graph_setup
    reply.value={"sufficient":False,"candidates":[],"limitations":["Need actual input"]}
    result=await run_bug_locator(request,context=context)
    assert result.status=="partial" and not result.data.candidates and len(calls)==1


@pytest.mark.asyncio
async def test_bad_citation_retries_once_then_fails(graph_setup):
    request,context,_,reply,calls=graph_setup
    reply.value={"sufficient":True,"candidates":[{**CAUSE,"location_id":2}],"limitations":[]}
    result=await run_bug_locator(request,context=context)
    assert result.status=="failed" and result.error.code=="INVALID_CITATION" and len(calls)==2


@pytest.mark.asyncio
async def test_permanent_model_error_is_safe_failure(graph_setup):
    request,context,_,reply,calls=graph_setup
    reply.value=RuntimeError("private-provider-detail")
    result=await run_bug_locator(request,context=context)
    assert result.status=="failed" and len(calls)==1 and "private-provider" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_timeout_is_retryable_without_returning_a_default_diagnosis(graph_setup):
    request,context,_,reply,calls=graph_setup
    reply.value=TimeoutError("private-provider-detail")
    result=await run_bug_locator(request,context=context)
    assert result.status=="failed" and result.error.code=="MODEL_TIMEOUT" and result.error.retryable
    assert result.data is None and len(calls)==2


@pytest.mark.asyncio
async def test_empty_model_output_fails_instead_of_default_report(graph_setup):
    request,context,_,reply,calls=graph_setup
    reply.value=None
    result=await run_bug_locator(request,context=context)
    assert result.status=="failed" and result.data is None and len(calls)==2


@pytest.mark.asyncio
async def test_index_changed_before_publish_discards_candidates(graph_setup,monkeypatch):
    request,context,_,_,_=graph_setup
    def changed(*a):raise failure("INDEX_CHANGED","private")
    monkeypatch.setattr(nodes,"validate_snapshot",changed)
    result=await run_bug_locator(request,context=context)
    assert result.status=="failed" and result.error.code=="INDEX_CHANGED" and result.data is None


@pytest.mark.asyncio
async def test_wrong_session_stops_before_context_and_model(graph_setup):
    request,context,_,_,calls=graph_setup
    request.session_id=uuid4()
    result=await run_bug_locator(request,context=context)
    assert result.error.code=="INVALID_INPUT" and not calls
