"""Offline smoke isolation and phase measurements; never load actual model weights."""
from contextlib import nullcontext
import json
import sys
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import pytest
import psutil

from backend.core import knowledge_base as kb
from backend.core.code_loader import make_chunk
from scripts import repo_qa_smoke as smoke
from scripts import validate_rag_gpu as monitor


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    user, repo = uuid4(), uuid4()
    chunks = [make_chunk(repo, "a" * 40, "sample.py", "one", 1, 1, "def one(): return 1"),
              make_chunk(repo, "a" * 40, "sample.py", "two", 2, 2, "def two(): return 2")]
    events = []
    def forbidden(*args, **kwargs):
        raise AssertionError("No Milvus, database mutation, index or reranker loading allowed")
    monkeypatch.setattr(kb, "KnowledgeBaseClient", forbidden)
    monkeypatch.setattr(kb, "index_repository", forbidden)
    from backend.core.reranker import BGEReranker
    monkeypatch.setattr(BGEReranker, "get_instance", forbidden)
    monkeypatch.setattr(smoke, "read_chunks", lambda *a: (
        SimpleNamespace(ensure_unchanged=lambda commit: events.append("head_checked")), "a"*40, chunks, {"chunks": 2}))
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=4*2**30))
    cuda = SimpleNamespace(is_available=lambda: True, is_initialized=lambda: True,
        synchronize=lambda: None, reset_peak_memory_stats=lambda: events.append("peak_reset"),
        mem_get_info=lambda: (5*2**30, 6*2**30), memory_allocated=lambda: 100,
        memory_reserved=lambda: 200, max_memory_allocated=lambda: 300, max_memory_reserved=lambda: 400)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    for name in ("FlagEmbedding", "FlagEmbedding.finetune", "FlagEmbedding.finetune.embedder",
                 "FlagEmbedding.finetune.embedder.encoder_only", "FlagEmbedding.finetune.embedder.encoder_only.m3"):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["FlagEmbedding.finetune.embedder.encoder_only.m3"].runner = object()
    def encode(texts, batch_size):
        assert len(texts) == 1 and batch_size == 1
        events.append("encode")
        return [[0.1]*1024], [{7: 0.5}]
    model = SimpleNamespace(tokenizer=SimpleNamespace(encode=lambda *a, **k: [1, 2]), encode=encode)
    def load():
        events.append("model_loaded")
        return model
    monkeypatch.setattr(kb.BGEMEmbedder, "get_instance", load)
    monkeypatch.setattr(kb, "release_models", lambda: events.append("released"))
    return SimpleNamespace(user=user, repo=repo, events=events, model=model, output=tmp_path/"smoke.json")


def test_two_chunks_no_vector_or_database_mutation(isolated):
    x = isolated
    assert smoke.smoke_worker(None, x.user, x.repo, x.output) == 0
    record = json.loads(x.output.read_text())
    assert record["status"] == "passed" and len(record["samples"]) == 2
    assert all(not record[k] for k in ("milvus_initialized", "database_writes", "vector_writes", "reranker_loaded", "colbert_output"))
    assert [p["name"] for p in record["phases"]] == ["framework_import", "model_load", "first_inference", "steady_inference"]
    for phase in record["phases"]:
        assert phase["status"] == "passed" and phase["seconds"] >= 0
        assert phase["peak_rss_mib"] > 0 and phase["minimum_available_ram_mib"] > 0
        assert phase["peak_cuda_reserved_mib"] >= phase["peak_cuda_allocated_mib"] >= 0
    assert x.events.count("model_loaded") == 1 and x.events.count("encode") == 2
    assert x.events[-2:] == ["head_checked", "released"]
    assert "dense_vecs" not in x.output.read_text()


def test_read_chunks_uses_readonly_transaction_and_owner_filter(tmp_path, monkeypatch):
    statements = []
    user, repo = uuid4(), uuid4()
    class Connection:
        def execute(self, statement):
            statements.append(str(statement))
            assert not any(word in str(statement).upper().split() for word in ("INSERT", "UPDATE", "DELETE", "CREATE"))
            return SimpleNamespace(one_or_none=lambda: SimpleNamespace(root_path=str(tmp_path)))
    connection = Connection()
    closed = []
    catalog = SimpleNamespace(engine=SimpleNamespace(connect=lambda: nullcontext(connection)),
        _identity=lambda c: None, close=lambda: closed.append(True))
    monkeypatch.setattr(smoke, "RepositoryCatalog", lambda settings: catalog)
    git = SimpleNamespace(clean_head=lambda: "a"*40,
        files=lambda commit: {"sample.py": "b"*40, "README.md": "c"*40},
        read_blob=lambda blob: "# Long document\n" + "documentation "*100 if blob == "c"*40 else "def one():\n    return 1\n\ndef two():\n    return 2\n")
    monkeypatch.setattr(smoke, "GitRepository", lambda *a: git)
    _, _, chunks, _ = smoke.read_chunks(SimpleNamespace(repo_allowed_roots=(tmp_path,)), user, repo)
    assert len(chunks) == 2 and closed == [True]
    assert all(chunk.source.file_path == "sample.py" for chunk in chunks)
    assert statements[0] == "SET TRANSACTION READ ONLY"
    assert "repositories.owner_id" in statements[1] and "users.is_active IS true" in statements[1]


def test_low_ram_worker_uses_normal_loading_and_records_resources(isolated, monkeypatch):
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=721*2**20))
    assert smoke.smoke_worker(None, isolated.user, isolated.repo, isolated.output) == 0
    record = json.loads(isolated.output.read_text())
    assert record['status']=='passed' and len(record['samples'])==2
    assert isolated.events.count('model_loaded')==1
    assert all(p['before']['ram_available_mib']==721 for p in record['phases'])


@pytest.mark.parametrize("bad", ["load", "dense", "sparse"])
def test_failure_records_phase_and_releases_without_writes(isolated, monkeypatch, bad):
    def fail(): raise RuntimeError("secret must not appear in evidence")
    if bad == "load":
        monkeypatch.setattr(kb.BGEMEmbedder, "get_instance", fail)
    else:
        isolated.model.encode = lambda *a, **k: ([[1.0]*3], [{1: 1.0}]) if bad == "dense" else ([[1.0]*1024], [{}])
    assert smoke.smoke_worker(None, isolated.user, isolated.repo, isolated.output) == 1
    record = json.loads(isolated.output.read_text())
    assert record["status"] == "failed" and record["phases"][-1]["status"] == "failed"
    assert isolated.events[-1] == "released"
    assert "secret must" not in isolated.output.read_text()


def test_parent_keeps_supervision_without_custom_ram_thresholds(isolated, monkeypatch):
    calls = []
    def guarded(command, output, **kw):
        calls.append((command, kw))
        return {"status": "failed"}
    monkeypatch.setattr(smoke, "run_guarded", guarded)
    assert smoke.run_smoke(isolated.user, isolated.repo, isolated.output) == 1
    assert 'start_mib' not in calls[0][1] and 'reserve_mib' not in calls[0][1]
    assert calls[0][1]['timeout']==600
    assert "--worker" in calls[0][0] and "smoke" in calls[0][0]
    assert "model_loaded" not in isolated.events


def test_evidence_is_not_overwritten(isolated):
    isolated.output.write_text("keep")
    with pytest.raises(ValueError, match="Evidence exists"):
        smoke.run_smoke(isolated.user, isolated.repo, isolated.output)
    with pytest.raises(FileExistsError):
        smoke.smoke_worker(None, isolated.user, isolated.repo, isolated.output)
    assert isolated.output.read_text() == "keep"


def test_phase_does_not_import_torch_or_initialize_cuda(monkeypatch):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    phases = []
    with monitor.measure_phase("cpu_only", phases):
        pass
    assert "torch" not in sys.modules
    assert phases[0]["before"]["cuda_allocated_mib"] is None
    assert phases[0]["after"]["vram_free_mib"] is None


def test_cli_smoke_dispatch_does_not_enter_formal_index(isolated, monkeypatch):
    from scripts import repo_qa
    monkeypatch.setattr(sys, "argv", ["repo_qa", "--user-id", str(isolated.user), "smoke", "--repo-id", str(isolated.repo), "--output", str(isolated.output)])
    monkeypatch.setattr(repo_qa, "get_settings", lambda: object())
    monkeypatch.setattr(repo_qa, "configure_logging", lambda *a, **k: None)
    called = []
    monkeypatch.setattr(smoke, "run_smoke", lambda *a: called.append(a) or 1)
    assert repo_qa.main() == 1 and called
    assert "model_loaded" not in isolated.events


def test_existing_bge_adapter_keeps_dense_sparse_and_disables_colbert():
    calls = []
    def encode(texts, **kwargs):
        calls.append(kwargs)
        return {"dense_vecs": [[0.1]*1024], "lexical_weights": [{"7": 0.5}]}
    adapter = SimpleNamespace(tokenizer=SimpleNamespace(encode=lambda *a, **k: [1]),
                              _model=SimpleNamespace(encode=encode))
    dense, sparse = kb.BGEMEmbedder.encode(adapter, ["def one(): return 1"], batch_size=1)
    assert len(dense[0]) == 1024 and sparse == [{7: 0.5}]
    assert calls == [{"batch_size": 1, "max_length": 8192, "return_dense": True,
                      "return_sparse": True, "return_colbert_vecs": False}]


def test_cleanup_failure_is_not_reported_as_success(isolated, monkeypatch):
    def fail(): raise RuntimeError("do not log secret")
    monkeypatch.setattr(kb, "release_models", fail)
    assert smoke.smoke_worker(None, isolated.user, isolated.repo, isolated.output) == 1
    record = json.loads(isolated.output.read_text())
    assert record["status"] == "failed" and record["cleanup_error_type"] == "RuntimeError"
    assert "do not log secret" not in isolated.output.read_text()
