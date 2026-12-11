"""Real isolated Git/file tests; DB doubles here are not multi-user acceptance."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.core import workcopies as w
from backend.core.repo_access import GitRepository
from backend.core.repo_errors import RepositoryError
from backend.core.repository_assessment import WorkcopyMetadata, WorkcopyOrigin


@pytest.fixture
def editing(tmp_path, monkeypatch):
    user, repository, workspace = uuid4(), uuid4(), uuid4()
    settings = SimpleNamespace(repo_allowed_roots=(tmp_path,))
    root = w.workcopy_root(settings, user, workspace); root.mkdir(parents=True)
    runner = w.local_git(root)
    runner.environment.update(GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
        GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_EMAIL='fixture@example.invalid')
    runner.run('init', '--quiet', '--template=')
    (root/'src').mkdir()
    (root/'src/core.py').write_text('def add(a, b):\n    return a + b\n', encoding='utf-8', newline='\n')
    (root/'README.md').write_text('original documentation\n', encoding='utf-8', newline='\n')
    (root/'LICENSE.txt').write_text('BSD fixture copyright\n', encoding='utf-8', newline='\n')
    runner.run('add', '--', 'src/core.py', 'README.md', 'LICENSE.txt')
    runner.run('commit', '--quiet', '-m', 'initial fixture')
    commit = GitRepository(root, (tmp_path,)).clean_head()
    metadata = WorkcopyMetadata(workspace_id=workspace,
        origin=WorkcopyOrigin(repository_id=uuid4(), source_url='https://github.com/pallets/itsdangerous', base_commit=commit),
        current_commit=commit, created_at=datetime.now(timezone.utc),
        license_hashes={'LICENSE.txt': hashlib.sha256((root/'LICENSE.txt').read_bytes()).hexdigest()})
    row = {'id': repository, 'owner_id': user, 'root_path': str(root), 'index_status': 'not_indexed',
           'indexed_commit': None, 'alias': 'fixture'}
    state = SimpleNamespace(metadata=metadata, row=row, root=root, user=user, repo=repository,
        settings=settings, base=commit, stores=0, fail_store=0, fail_ref=False)
    @contextmanager
    def own(*args):
        assert args == (settings, user, repository)
        git = w.local_git(root)
        original = git.run
        def run(*args, **kwargs):
            if state.fail_ref and args[0] == 'update-ref':
                raise RuntimeError('isolated Git publication fault')
            return original(*args, **kwargs)
        git.run = run
        yield None, row, state.metadata, git
    def store(c, record, value):
        state.stores += 1
        if state.stores == state.fail_store:
            raise RuntimeError('isolated DB publication fault')
        state.metadata = value
    monkeypatch.setattr(w, 'owner_workcopy', own)
    monkeypatch.setattr(w, 'store_workcopy_metadata', store)
    return state


def write(state, path, content, expected=None):
    return w.change_draft(state.settings, state.user, state.repo,
        w.DraftWrite(path=path, content=content, expected_commit=state.metadata.current_commit, expected_hash=expected))


def save(state, operation=None):
    return w.save_workcopy_version(state.settings, state.user, state.repo,
        w.SaveVersion(expected_commit=state.metadata.current_commit, operation_id=operation or uuid4(), message='verified test version'))


def test_saved_source_ignores_new_drafts_and_keeps_old_commit(editing):
    from backend.core.repo_access import source_repository
    s = editing
    write(s, 'new.py', 'def value(): return 1\n')
    first = save(s)['commit']
    saved = w.workcopy_file(s.settings, s.user, s.repo, 'new.py')
    write(s, 'new.py', 'def value(): return 2\n', saved['content_hash'])
    second = save(s)['commit']
    current = w.workcopy_file(s.settings, s.user, s.repo, 'new.py')
    write(s, 'new.py', 'def value(): return 3\n', current['content_hash'])
    record = SimpleNamespace(**s.row, source_metadata=s.metadata.model_dump(mode='json'))
    git = source_repository(record, s.settings, first)
    git.ensure_unchanged(first)
    assert 'return 1' in git.read_blob(git.files(first)['new.py'])
    assert 'return 3' in (s.root/'new.py').read_text()
    assert second == s.metadata.current_commit
    with pytest.raises(RepositoryError):
        git.ensure_unchanged(second)
    with pytest.raises(RepositoryError):
        git.files(second)


def test_snapshot_binding_uses_real_evidence_and_rejects_cross_workspace(editing):
    from backend.core.dynamic_source import workcopy_snapshot
    s = editing
    # A real manifest is required by the unchanged scoring policy.
    (s.root/'pyproject.toml').write_text('[project]\nname="fixture"\nversion="0.1"\n', encoding='utf-8')
    git = w.local_git(s.root)
    git.environment.update(GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
        GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_EMAIL='fixture@example.invalid')
    git.run('add', '--', 'pyproject.toml'); git.run('commit', '--quiet', '-m', 'manifest')
    base = GitRepository(s.root, s.settings.repo_allowed_roots).clean_head()
    s.metadata = s.metadata.model_copy(update={'origin': s.metadata.origin.model_copy(update={'base_commit': base}), 'current_commit': base})
    record = SimpleNamespace(**s.row, source_metadata=s.metadata.model_dump(mode='json'))
    binding = workcopy_snapshot(record, s.settings)
    assert binding.commit == base and binding.repository_id == s.repo
    assert binding.assessment['scoring']['evidence_status'] == 'sufficient'
    (s.root/'src/core.py').write_text('uncommitted broken draft', encoding='utf-8')
    assert workcopy_snapshot(record, s.settings, binding=binding) == binding
    with pytest.raises(RepositoryError) as denied:
        workcopy_snapshot(record, s.settings, binding=binding.model_copy(update={'workspace_id': uuid4()}))
    assert denied.value.code == 'WORKCOPY_COMMIT_MISMATCH'
    # A failed publication blocks new tasks, but cannot invalidate an already pinned object.
    s.fail_store = s.stores + 2
    with pytest.raises(RuntimeError):
        save(s)
    pending_record = SimpleNamespace(**s.row, source_metadata=s.metadata.model_dump(mode='json'))
    assert s.metadata.pending_save is not None
    assert workcopy_snapshot(pending_record, s.settings, binding=binding) == binding
    with pytest.raises(RepositoryError) as pending:
        workcopy_snapshot(pending_record, s.settings)
    assert pending.value.code == 'WORKCOPY_SAVE_INCOMPLETE'


def test_incomplete_saved_source_is_pending_not_zero_score(editing):
    from backend.core.dynamic_source import workcopy_snapshot
    s = editing
    record = SimpleNamespace(**s.row, source_metadata=s.metadata.model_dump(mode='json'))
    with pytest.raises(RepositoryError) as pending:
        workcopy_snapshot(record, s.settings)
    assert pending.value.code == 'REPOSITORY_ASSESSMENT_REQUIRED'


def test_unpublished_object_cannot_be_selected_for_task(editing):
    from backend.core.repo_access import source_repository
    s = editing
    record = SimpleNamespace(**s.row, source_metadata=s.metadata.model_dump(mode='json'))
    with pytest.raises(RepositoryError):
        source_repository(record, s.settings, 'a'*40)


def test_draft_create_read_modify_delete_and_hash_conflicts(editing):
    s = editing
    created = write(s, 'new.py', 'def value(): return 1\n')
    assert GitRepository(s.root, s.settings.repo_allowed_roots).git('rev-parse', '--verify', 'HEAD^{commit}').decode().strip() == s.base
    read = w.workcopy_file(s.settings, s.user, s.repo, 'new.py')
    assert read['content_hash'] == created['content_hash'] and read['commit'] is None
    modified = write(s, 'new.py', 'def value(): return 2\n', read['content_hash'])
    with pytest.raises(RepositoryError) as error:
        write(s, 'new.py', 'must not overwrite', read['content_hash'])
    assert error.value.code == 'WORKCOPY_CONFLICT'
    assert 'return 2' in (s.root/'new.py').read_text()
    w.change_draft(s.settings, s.user, s.repo, w.DraftDelete(path='new.py', expected_commit=s.base,
        expected_hash=modified['content_hash']), True)
    assert not (s.root/'new.py').exists()


@pytest.mark.parametrize('path', ['../escape.py', '/absolute.py', 'C:/escape.py', 'sub/../a.py'])
def test_noncanonical_paths_rejected_before_filesystem(path):
    with pytest.raises(ValidationError):
        w.DraftWrite(path=path, content='', expected_commit='a'*40, expected_hash=None)


@pytest.mark.parametrize('path', ['.git/config', '.env.py', 'CON.py', 'src/core.py:stream', 'LICENSE.txt'])
def test_metadata_secret_device_stream_and_license_writes_rejected(editing, path):
    with pytest.raises((RepositoryError, ValidationError)):
        write(editing, path, 'unsafe')


def test_real_git_versions_and_diff_include_add_modify_delete(editing):
    s = editing
    original = w.workcopy_file(s.settings, s.user, s.repo, 'README.md')
    write(s, 'README.md', 'changed documentation\n', original['content_hash'])
    write(s, 'new.py', 'def value(): return 2\n')
    old = w.workcopy_file(s.settings, s.user, s.repo, 'src/core.py')
    w.change_draft(s.settings, s.user, s.repo, w.DraftDelete(path='src/core.py', expected_commit=s.base,
        expected_hash=old['content_hash']), True)
    draft = w.workcopy_diff(s.settings, s.user, s.repo)
    assert any(p.startswith('A\tnew.py') for p in draft['changes'])
    assert any(p.startswith('D\tsrc/core.py') for p in draft['changes'])
    assert '+changed documentation' in draft['patch']
    operation = uuid4(); result = save(s, operation)
    assert result['commit'] != s.base and s.metadata.current_commit == result['commit']
    assert GitRepository(s.root, s.settings.repo_allowed_roots).clean_head() == result['commit']
    versions = w.workcopy_versions(s.settings, s.user, s.repo)['items']
    assert [v['commit'] for v in versions] == [result['commit'], s.base]
    historic = w.workcopy_file(s.settings, s.user, s.repo, 'src/core.py', s.base)
    assert historic['content'] == old['content']
    formal = w.workcopy_diff(s.settings, s.user, s.repo, s.base, result['commit'])
    assert formal['patch'] == draft['patch']
    assert save(s, operation)['commit'] == result['commit']
    with pytest.raises(RepositoryError) as error:
        save(s)
    assert error.value.code == 'WORKCOPY_NO_CHANGES'
    assert len(w.workcopy_versions(s.settings, s.user, s.repo)['items']) == 2


@pytest.mark.parametrize('phase', ['before_ref', 'after_ref'])
def test_interrupted_publication_retains_old_version_and_resumes(editing, phase):
    s = editing; write(s, 'new.py', 'def value(): return 2\n')
    operation = uuid4()
    s.fail_ref = phase == 'before_ref'; s.fail_store = 2 if phase == 'after_ref' else 0
    with pytest.raises(RuntimeError):
        save(s, operation)
    assert s.metadata.current_commit == s.base and s.metadata.pending_save is not None
    assert (s.root/'new.py').read_text() == 'def value(): return 2\n'
    with pytest.raises(RepositoryError):
        write(s, 'another.py', 'must remain blocked')
    s.fail_ref = False; s.fail_store = 0
    result = save(s, operation)
    assert s.metadata.pending_save is None and s.metadata.current_commit == result['commit']
    assert GitRepository(s.root, s.settings.repo_allowed_roots).clean_head() == result['commit']
    assert len(w.workcopy_versions(s.settings, s.user, s.repo)['items']) == 2
