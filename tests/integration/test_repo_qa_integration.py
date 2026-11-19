"""Existing devagent services; rollback accounts/registrations, own-row Milvus cleanup."""

import asyncio
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select, text

from backend.config import get_settings, PROJECT_ROOT
from backend.core.knowledge_base import KnowledgeBaseClient, index_repository, release_models
from backend.core.repo_access import RepositoryCatalog
from backend.db.models import User, Repository
from scripts.prepare_demo_repository import prepare_demo_repository

pytestmark = pytest.mark.integration


@pytest.fixture
def repository_context():
    password = os.environ.get("DEVAGENT_TEST_OWNER_PASSWORD")
    if not password:
        pytest.skip("Process-only owner password required for transaction rollback fixtures")
    settings = get_settings()
    owner = create_engine(settings.database_url.set(drivername="postgresql+psycopg", username="eduagent_user", password=password), hide_parameters=True)
    identity, repo_id, kb = uuid4(), None, None
    root = prepare_demo_repository()
    try:
        with owner.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(insert(User).values(id=identity, username="rag_fixture_"+uuid4().hex,
                                                       password_hash="rollback-fixture-not-a-login"))
                connection.execute(text("SET LOCAL ROLE devagent_user"))
                class BorrowedConnection:
                    def execute(self, *a, **kw): return connection.execute(*a, **kw)
                    def scalar(self, *a, **kw): return connection.scalar(*a, **kw)
                    def commit(self): pass  # The outer fixture owns this transaction.
                    def rollback(self): pass
                class BorrowedEngine:
                    @contextmanager
                    def connect(self): yield BorrowedConnection()
                    def dispose(self): pass
                engine = BorrowedEngine()
                catalog = RepositoryCatalog(settings, engine=engine)
                repo_id = catalog.register(root, "rollback-demo-"+uuid4().hex, identity)
                kb = KnowledgeBaseClient(settings)
                yield SimpleNamespace(settings=settings, engine=engine, catalog=catalog, kb=kb,
                                      user_id=identity, repo_id=repo_id, root=root, connection=connection)
            finally:
                try:
                    if kb is not None and repo_id is not None:
                        kb.delete_repository(repo_id)  # Only this fixture's newly generated UUID.
                        kb.flush()
                finally:
                    if kb is not None: kb.close()
                    transaction.rollback()
    finally:
        owner.dispose()
        release_models()


def test_real_postgres_and_milvus_scoped_index_roundtrip(repository_context):
    ctx = repository_context
    class Tokenizer:
        def encode(self, value, **kw): return list(value)
    class ControlledEmbedding:
        tokenizer = Tokenizer()
        def encode(self, texts): return [[1.0]+[0.0]*1023 for _ in texts], [{1: .5} for _ in texts]
    result = index_repository(ctx.repo_id, ctx.user_id, ctx.catalog, ctx.kb, ControlledEmbedding())
    assert result["status"] == "ready" and result["chunks"] > 0
    assert ctx.connection.scalar(text("SELECT current_user")) == "devagent_user"
    status = ctx.connection.execute(select(Repository.index_status, Repository.indexed_commit).where(Repository.id == ctx.repo_id)).one()
    assert tuple(status) == ("ready", result["commit"])
    chunks = ctx.kb.hybrid_search(ctx.repo_id, result["commit"], [1.0]+[0.0]*1023, {1: .5})
    assert chunks and all(c.source.repository == ctx.repo_id and c.source.commit == result["commit"] for c in chunks)
    again = index_repository(ctx.repo_id, ctx.user_id, ctx.catalog, ctx.kb, ControlledEmbedding())
    assert again["chunks"] == result["chunks"] and ctx.kb.count(ctx.repo_id, result["commit"]) == result["chunks"]
    with pytest.raises(Exception):
        with ctx.catalog.locked(ctx.repo_id, uuid4()): pass


@pytest.mark.asyncio
async def test_real_storage_graph_with_explicitly_controlled_models(repository_context, monkeypatch):
    """Validate worker-thread IO/citations; deliberately not a model-effectiveness test."""
    from backend.agents.contracts import ExecutionContext
    from backend.agents.repo_qa import nodes
    from backend.agents.repo_qa.graph import run_repo_qa
    from backend.agents.repo_qa.state import RepoQAInput
    from backend.core.reranker import RankedDocument
    ctx = repository_context
    class ControlledEmbedding:
        tokenizer = SimpleNamespace(encode=lambda value, **kw: list(value))
        def encode(self, texts): return [[1.0]+[0.0]*1023 for _ in texts], [{1: .5} for _ in texts]
        def encode_query(self, question): return [1.0]+[0.0]*1023, {1: .5}
    index_repository(ctx.repo_id, ctx.user_id, ctx.catalog, ctx.kb, ControlledEmbedding())
    monkeypatch.setattr(nodes, "get_catalog", lambda: RepositoryCatalog(ctx.settings, engine=ctx.engine))
    monkeypatch.setattr(nodes.BGEMEmbedder, "get_instance", lambda: ControlledEmbedding())
    monkeypatch.setattr(nodes.BGEReranker, "get_instance", lambda: SimpleNamespace(
        rerank_with_confidence=lambda query, candidates, top_k: ([RankedDocument(c, .95, False) for c in candidates[:top_k]], .95)))
    class ControlledAnswer:
        async def ainvoke(self, messages):
            return {"answer": "Controlled test answer [来源1]", "sufficient": True, "citation_ids": [1]}
    monkeypatch.setattr(nodes, "get_answer_model", lambda: ControlledAnswer())
    session = uuid4()
    result = await run_repo_qa(RepoQAInput(repo_id=ctx.repo_id, session_id=session, question="解释 `accounts.py` 中的 `AccountStore.create`"),
        context=ExecutionContext(user_id=ctx.user_id, session_id=session, request_id=uuid4()))
    assert result.status == "done", result.error
    assert result.data.sources and all(s.repository == ctx.repo_id for s in result.data.sources)
    assert result.data.retrieval.candidates > 0 and result.data.retrieval.top_score == .95


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("DEVAGENT_RUN_LOCAL_RAG_MODELS") != "1", reason="Explicit local-model opt-in required")
async def test_real_bge_milvus_rerank_and_deepseek_qa(repository_context, monkeypatch):
    if os.environ.get("DEVAGENT_RUN_LOCAL_RAG_MODELS") != "1":
        pytest.skip("Explicit DEVAGENT_RUN_LOCAL_RAG_MODELS=1 required for full models and provider calls")
    from backend.agents.contracts import ExecutionContext
    from backend.agents.repo_qa import nodes
    from backend.agents.repo_qa.graph import run_repo_qa
    from backend.agents.repo_qa.state import RepoQAInput
    from backend.core.llm_factory import LLMFactory
    ctx = repository_context
    monkeypatch.setattr(nodes, "get_catalog", lambda: RepositoryCatalog(ctx.settings, engine=ctx.engine))
    from scripts.validate_rag_gpu import ResourceSampler, snapshot
    import torch
    output = Path(os.environ.get("DEVAGENT_RAG_RESULT_PATH", PROJECT_ROOT / "docs/environment_checks/s3_repo_qa_live.json")).resolve()
    if not output.is_relative_to(PROJECT_ROOT / "docs/environment_checks"):
        raise ValueError("Test evidence must stay in docs/environment_checks")
    if os.environ.get("DEVAGENT_RAG_RESULT_PATH") and output.exists():
        raise ValueError("Evidence exists; choose a new output path rather than overwrite it")
    sampler = ResourceSampler().start()
    workflow_started = time.perf_counter()
    record = {"fixture": "public synthetic account/retry repository", "controlled_vectors": False,
              "provider_model": ctx.settings.deepseek_model_chat, "gpu_available": torch.cuda.is_available()}
    if torch.cuda.is_available():
        record["resources_before"] = snapshot(torch)
        torch.cuda.reset_peak_memory_stats()
    try:
        phase_started = time.perf_counter()
        record["index"] = await asyncio.to_thread(index_repository, ctx.repo_id, ctx.user_id, ctx.catalog, ctx.kb)
        record["index_seconds"] = round(time.perf_counter() - phase_started, 3)
        if torch.cuda.is_available(): record["resources_after_index"] = snapshot(torch)
        session = uuid4()
        phase_started = time.perf_counter()
        result = await run_repo_qa(RepoQAInput(repo_id=ctx.repo_id, session_id=session,
            question="在 `accounts.py` 中，`AccountStore.create` 遇到重复用户名会做什么？请引用代码。"),
            context=ExecutionContext(user_id=ctx.user_id, session_id=session, request_id=uuid4()))
        record["response"] = result.model_dump(mode="json")
        record["qa_seconds"] = round(time.perf_counter() - phase_started, 3)
        assert result.status == "done", {"status": result.status, "error": result.error.model_dump() if result.error else None}
        assert "ValueError" in result.content
        assert any(s.file_path == "accounts.py" for s in result.data.sources)
        record["status"] = "passed"
    except BaseException as exc:
        record["error_type"] = type(exc).__name__
        record["error_code"] = getattr(exc, "code", None)
        raise
    finally:
        await LLMFactory.aclose()
        sampler.finish()
        record.update(workflow_seconds=round(time.perf_counter() - workflow_started, 3),
            peak_rss_mib=round(sampler.peak_rss / 2**20, 2), minimum_available_ram_mib=round(sampler.minimum_ram / 2**20, 2))
        if torch.cuda.is_available():
            record.update(resources_after_qa=snapshot(torch),
                peak_cuda_allocated_mib=round(torch.cuda.max_memory_allocated() / 2**20, 2),
                peak_cuda_reserved_mib=round(torch.cuda.max_memory_reserved() / 2**20, 2))
        output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
