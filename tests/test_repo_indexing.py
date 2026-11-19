from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core import knowledge_base as kb
from backend.core.repo_access import GitRepository
from scripts.prepare_demo_repository import prepare_demo_repository


@pytest.fixture
def setup(tmp_path):
    base = tmp_path / "repos"
    root = prepare_demo_repository(base)
    states = []
    identity, owner = uuid4(), uuid4()
    session = SimpleNamespace(record=SimpleNamespace(id=identity, owner_id=owner, root_path=str(root)),
                              set_status=lambda *args, **kwargs: states.append((args, kwargs)))
    class Catalog:
        settings = SimpleNamespace(repo_allowed_roots=(base,))
        @contextmanager
        def locked(self, repo, user):
            assert repo == identity and user == owner
            yield session
    class Tokenizer:
        def encode(self, value, **kw): return list(value)
    class Embedder:
        tokenizer = Tokenizer()
        def encode(self, texts): return [[0.0] * 1024 for _ in texts], [{1: .5} for _ in texts]
    class Store:
        def __init__(self): self.rows, self.deleted, self.fail = {}, [], False
        def delete_repository(self, repo): self.deleted.append(repo); self.rows.clear()
        def upsert(self, chunks, dense, sparse):
            if self.fail: raise RuntimeError("fixture storage failure")
            self.rows.update({c.id: c for c in chunks})
        def flush(self): pass
        def count(self, repo, commit): return len(self.rows)
    return SimpleNamespace(repo=identity, owner=owner, root=root, catalog=Catalog(), embedder=Embedder(), store=Store(), states=states)


def test_repeat_index_is_scoped_idempotent_and_only_ready_after_count_check(setup):
    ctx = setup
    result = kb.index_repository(ctx.repo, ctx.owner, ctx.catalog, ctx.store, ctx.embedder)
    old_ids = set(ctx.store.rows)
    again = kb.index_repository(ctx.repo, ctx.owner, ctx.catalog, ctx.store, ctx.embedder)
    assert result["status"] == again["status"] == "ready"
    assert old_ids == set(ctx.store.rows) and ctx.store.deleted == [ctx.repo, ctx.repo]
    assert ctx.states[-1][0] == ("ready", result["commit"])


def test_partial_storage_failure_marks_failed_not_ready(setup):
    ctx = setup
    ctx.store.fail = True
    with pytest.raises(RuntimeError): kb.index_repository(ctx.repo, ctx.owner, ctx.catalog, ctx.store, ctx.embedder)
    assert ctx.states[0][0] == ("indexing",) and ctx.states[-1][0] == ("failed",)
    assert ctx.states[-1][1]["error"] == "INDEX_FAILED"


def test_dirty_repository_rejected_before_any_deletion(setup):
    ctx = setup
    (ctx.root / "accounts.py").write_text("uncommitted")
    with pytest.raises(Exception): kb.index_repository(ctx.repo, ctx.owner, ctx.catalog, ctx.store, ctx.embedder)
    assert not ctx.store.deleted and ctx.states[-1][0] == ("failed",)
