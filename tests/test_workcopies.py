from datetime import datetime, timezone
import hashlib
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.core.repo_access import GitRepository, readable_repository_condition
from backend.core.repo_errors import RepositoryError, WorkcopyExecutionDisabled
from backend.core.repository_assessment import WorkcopyMetadata, WorkcopyOrigin
from backend.core.repository_scoring import enforce_repository_scope
from backend.core.workcopies import CreateWorkcopy, _copy_git, validate_workcopy_path, workcopy_root
from backend.db.models import Repository


def provenance(**overrides):
    value = dict(workspace_id=uuid4(), origin=WorkcopyOrigin(repository_id=uuid4(),
        source_url='https://github.com/pallets/itsdangerous', base_commit='a'*40),
        current_commit='a'*40, created_at=datetime.now(timezone.utc), license_hashes={'LICENSE': 'b'*64})
    return WorkcopyMetadata(**{**value, **overrides})


def test_creation_accepts_only_fixed_commit_not_identity_or_path():
    for field in ('user_id', 'owner_id', 'root_path', 'workspace_id', 'source_metadata'):
        with pytest.raises(ValidationError):
            CreateWorkcopy(base_commit='a'*40, **{field: str(uuid4())})
    with pytest.raises(ValidationError):
        CreateWorkcopy(base_commit='HEAD')


def test_metadata_does_not_pretend_to_support_saved_versions():
    with pytest.raises(ValidationError):
        provenance(current_commit='c'*40)
    with pytest.raises(ValidationError):
        provenance(created_at=datetime.now())


def test_workcopy_never_falls_back_to_legacy_professional_execution():
    raw = provenance().model_dump(mode='json')
    with pytest.raises(WorkcopyExecutionDisabled):
        enforce_repository_scope(raw)
    enforce_repository_scope(raw, allow_workcopy_read=True)
    with pytest.raises(RepositoryError) as error:
        enforce_repository_scope({'source_kind': 'user_workcopy'}, allow_workcopy_read=True)
    assert error.value.code == 'WORKCOPY_INVALID'
    from backend.core.dynamic_source import approved_snapshot
    with pytest.raises(WorkcopyExecutionDisabled):
        approved_snapshot(SimpleNamespace(source_metadata=raw))


def test_legacy_non_mapping_values_keep_existing_validation_behavior():
    enforce_repository_scope(uuid4())


def test_publication_does_not_make_other_users_copy_readable():
    user, copy = uuid4(), uuid4()
    condition = readable_repository_condition(user, SimpleNamespace(public_repository_ids=(copy,)))
    sql = str(select(Repository.id).where(condition).compile(dialect=postgresql.dialect(),
        compile_kwargs={'literal_binds': True}))
    assert 'users.is_active IS true' in sql
    assert 'repositories.owner_id =' in sql and 'user_workcopy' in sql and 'coalesce' in sql


def test_paths_are_server_owned_and_user_specific(tmp_path):
    settings = SimpleNamespace(repo_allowed_roots=(tmp_path,))
    owner, other, metadata = uuid4(), uuid4(), provenance()
    root = workcopy_root(settings, owner, metadata.workspace_id)
    validate_workcopy_path(settings, root, owner, metadata)
    with pytest.raises(RepositoryError):
        validate_workcopy_path(settings, root, other, metadata)
    with pytest.raises(RepositoryError):
        validate_workcopy_path(settings, tmp_path / 'public_catalog', owner, metadata)


@pytest.mark.parametrize('registered', [False, True])
def test_failure_cleans_only_unregistered_new_directory(tmp_path, monkeypatch, registered):
    """Offline database double; real directory cleanup, not multi-user acceptance."""
    from contextlib import contextmanager
    from backend.core import workcopies
    from backend.core.repository_assessment import GithubSourceMetadata, TechnicalAssessment
    owner, source_id = uuid4(), uuid4()
    settings = SimpleNamespace(repo_allowed_roots=(tmp_path,), public_repository_ids=(source_id,))
    source = tmp_path / 'public'; source.mkdir()
    meta = GithubSourceMetadata(repository_owner='pallets', repository_name='itsdangerous', default_branch='main',
        fetched_commit='a'*40, fetched_at=datetime.now(timezone.utc), tree=[], assessment=TechnicalAssessment(
            commit='a'*40, technical_directions=[], stacks=[], modules=[], related_content=[],
            unsupported_or_unknown=[], evidence=[], sampled_paths=[], sampling_notes=[], task_scope={}))
    class Result:
        def mappings(self): return self
        def one_or_none(self): return None
    class Connection:
        def scalar(self, query, *args):
            return (uuid4() if registered else None) if 'root_path' in str(query) else True
        def execute(self, *args): return Result()
        def commit(self): pass
        def rollback(self): pass
    class Catalog:
        @contextmanager
        def connect(self): yield Connection()
        def _identity(self, c): pass
        @contextmanager
        def read_locked(self, *args):
            yield SimpleNamespace(record=SimpleNamespace(root_path=str(source), source_metadata=meta.model_dump(mode='json')))
        def register(self, *args, **kwargs): raise RuntimeError('uncertain registration')
    catalog = Catalog(); catalog.engine = catalog
    class Git:
        def __init__(self, root, *args): self.root = root
        def ensure_unchanged(self, commit): pass
        def git(self, *args): return b'fixed tree'
    monkeypatch.setattr(workcopies, 'GitRepository', Git)
    monkeypatch.setattr(workcopies, '_copy_git', lambda *args: {'LICENSE': 'b'*64})
    parent = tmp_path / 'workcopies' / str(owner)
    neighbor = parent / uuid4().hex; neighbor.mkdir(parents=True)
    (neighbor / 'keep.py').write_text('existing content', encoding='utf-8')
    with pytest.raises(RuntimeError):
        workcopies.create_workcopy(settings, owner, source_id, CreateWorkcopy(base_commit='a'*40), catalog=catalog)
    assert (neighbor / 'keep.py').read_text() == 'existing content'
    assert len(list(parent.iterdir())) == (2 if registered else 1)


@pytest.mark.parametrize('shallow', [False, True])
def test_real_git_copy_preserves_commit_tree_license_without_shared_objects(tmp_path, shallow):
    settings = SimpleNamespace(repo_allowed_roots=(tmp_path,))
    source, target = tmp_path / 'public', tmp_path / 'copy'
    source.mkdir(); target.mkdir()
    def git(*args):
        return subprocess.check_output(['git', '-c', 'core.hooksPath=', '-C', str(source), *args])
    git('init', '--quiet', '--template=')
    git('config', '--local', 'core.autocrlf', 'false')
    (source / 'LICENSE.txt').write_text('BSD test copyright\n', encoding='utf-8')
    (source / 'module.py').write_text('def example(): return 1\n', encoding='utf-8')
    (source / 'pyproject.toml').write_text('[project]\nname="fixture"\n', encoding='utf-8')
    git('add', 'LICENSE.txt', 'module.py', 'pyproject.toml')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '--quiet', '-m', 'fixture')
    commit = git('rev-parse', 'HEAD').decode().strip()
    if shallow:
        (source / '.git/shallow').write_text(commit + '\n', encoding='ascii', newline='\n')
    def fingerprints():
        return {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in source.rglob('*') if p.is_file()}
    before = fingerprints()
    licenses = _copy_git(settings, source, target, commit)
    assert before == fingerprints()
    assert licenses == {'LICENSE.txt': hashlib.sha256((source / 'LICENSE.txt').read_bytes()).hexdigest()}
    copied, original = GitRepository(target, (tmp_path,)), GitRepository(source, (tmp_path,))
    assert copied.clean_head() == commit
    assert copied.git('ls-tree', '-rz', '--full-tree', commit) == original.git('ls-tree', '-rz', '--full-tree', commit)
    assert not (target / '.git/objects/info/alternates').exists()
    assert not (target / '.git/commondir').exists()
    for p in target.rglob('*'):
        if p.is_file():
            assert p.stat().st_nlink == 1
    (target / 'module.py').write_text('changed only in copy', encoding='utf-8')
    assert (source / 'module.py').read_text() == 'def example(): return 1\n'
    assert original.clean_head() == commit
