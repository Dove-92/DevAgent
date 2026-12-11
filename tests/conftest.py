"""Keep existing offline Agent tests independent of optional public-store/model I/O."""
import pytest


@pytest.fixture
def legacy_snapshot_catalog(monkeypatch):
    """Explicit fixture for existing graph-only doubles, not integration/permission tests."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from backend.core import dynamic_source
    class Catalog:
        @contextmanager
        def read_locked(self,repo,user):
            yield SimpleNamespace(record=SimpleNamespace(source_metadata={}))
        def close(self):pass
    monkeypatch.setattr(dynamic_source,'RepositoryCatalog',lambda settings:Catalog())


@pytest.fixture(autouse=True)
def offline_optional_public_knowledge(request):
    # Foundation owns async client lifecycle + total network guards, and never runs Agent nodes.
    if request.node.get_closest_marker('integration') or request.node.module.__name__.endswith('test_foundation'):
        return
    monkeypatch=request.getfixturevalue('monkeypatch')
    from backend.core import public_knowledge

    async def no_external_public_lookup(*args, **kwargs):
        return public_knowledge.empty_context()

    monkeypatch.setattr(public_knowledge, 'prepare_public_knowledge', no_external_public_lookup)
