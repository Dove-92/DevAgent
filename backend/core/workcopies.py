"""Owner-only workcopies, file drafts and native Git versions; no Agent writes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
from uuid import UUID, uuid4
import tempfile

from sqlalchemy import select, text, update
from pydantic import Field, TypeAdapter

from backend.agents.contracts import CommitSHA, ContentHash, ContractModel, RelativePath
from backend.core.repo_access import GitRepository, RepositoryCatalog, _no_links, failure, allowed_file
from backend.core.repository_assessment import GithubSourceMetadata, WorkcopyMetadata, WorkcopyOrigin, WorkcopySave
from backend.db.models import Repository, User


class CreateWorkcopy(ContractModel):
    base_commit: CommitSHA


def workcopy_root(settings, owner_id, workspace_id):
    return Path(settings.repo_allowed_roots[0]) / 'workcopies' / str(UUID(str(owner_id))) / UUID(str(workspace_id)).hex


def validate_workcopy_path(settings, root, owner_id, metadata):
    expected = workcopy_root(settings, owner_id, metadata.workspace_id)
    root = Path(root)
    _no_links(root)
    _no_links(expected)
    if not root.is_absolute() or root != expected or root.resolve() != expected.resolve():
        raise failure('PATH_DENIED', '工作副本不在当前用户的独立目录中。')


def _active(c, owner_id):
    if c.scalar(select(User.id).where(User.id == owner_id, User.is_active.is_(True))) is None:
        raise failure('REPOSITORY_NOT_FOUND', '当前用户不可访问此工作副本。')


def validate_workcopy_record(catalog, c, row, user_id):
    if row['owner_id'] != user_id:
        raise failure('REPOSITORY_NOT_FOUND', '工作副本不存在或不属于当前用户。')
    try:
        metadata = WorkcopyMetadata.model_validate(row['source_metadata'])
    except ValueError:
        raise failure('WORKCOPY_INVALID', '工作副本来源记录异常；没有覆盖或重新创建目录。') from None
    validate_workcopy_path(catalog.settings, row['root_path'], user_id, metadata)
    origin = c.execute(select(Repository.source_url, Repository.source_metadata).where(
        Repository.id == metadata.origin.repository_id)).mappings().one_or_none()
    if (origin is None or origin['source_url'] != metadata.origin.source_url
            or origin['source_metadata'].get('source_kind') != 'public_github'
            or origin['source_metadata'].get('fetched_commit') != metadata.origin.base_commit):
        raise failure('WORKCOPY_ORIGIN_UNAVAILABLE', '原始来源记录缺失或不一致，请联系管理员核查；已有副本仍保留。')
    try:
        git = GitRepository(Path(row['root_path']), catalog.settings.repo_allowed_roots)
        head = git.git('rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
        accepted = {metadata.current_commit}
        if metadata.pending_save:
            accepted.add(metadata.pending_save.to_commit)
        if head not in accepted:
            raise failure('WORKCOPY_INVALID', 'Git HEAD与登记版本不一致；请核查，不会自动覆盖文件。')
        for path, expected in metadata.license_hashes.items():
            file = git.root / path
            _no_links(file)
            if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
                raise failure('WORKCOPY_INVALID', '工作副本许可证文件发生变化。')
    except OSError:
        raise failure('WORKCOPY_UNAVAILABLE', '工作副本目录或文件缺失；没有自动覆盖或重新创建。') from None
    return metadata


def _view(row, metadata):
    return {'id': str(row['id']), 'alias': row['alias'], 'workspace_id': str(metadata.workspace_id),
            'index_status': row['index_status'], 'indexed_commit': row['indexed_commit'],
            'source_url': metadata.origin.source_url, 'source_metadata': metadata.model_dump(mode='json'),
            'professional_tasks_enabled': metadata.pending_save is None, 'read_only': False, 'editable': True}


def _row(c, user_id, **conditions):
    return c.execute(select(Repository.__table__).where(Repository.owner_id == user_id,
        *(getattr(Repository, k) == v for k, v in conditions.items()))).mappings().one_or_none()


def open_workcopy(settings, user_id, repo_id, *, catalog=None):
    owned = catalog is None
    catalog = catalog or RepositoryCatalog(settings)
    try:
        with catalog.engine.connect() as c:
            catalog._identity(c)
            _active(c, user_id)
            row = _row(c, user_id, id=repo_id)
            if row is None or row['source_metadata'].get('source_kind') != 'user_workcopy':
                raise failure('REPOSITORY_NOT_FOUND', '工作副本不存在或不属于当前用户。')
            return _view(row, validate_workcopy_record(catalog, c, row, user_id))
    finally:
        if owned:
            catalog.close()


def _copy_git(settings, source, destination, commit):
    # Reuse the bounded Git subprocess/cleanup machinery, with file-only transport.
    from backend.core.github_repository import SnapshotGit, snapshot_tree
    runner = SnapshotGit(destination, '127.0.0.1')
    runner.command += ['-c', 'protocol.https.allow=never', '-c', 'protocol.file.allow=always']
    runner.run('init', '--quiet', '--template=', str(destination))
    runner.run('config', '--local', 'core.symlinks', 'false')
    runner.run('fetch', '--quiet', '--no-tags', '--no-recurse-submodules', '--update-shallow', '--', str(source), commit)
    entries = snapshot_tree(runner, commit)
    if any(e.mode not in ('100644', '100755') for e in entries):
        raise failure('WORKCOPY_UNSUPPORTED', '此批工作副本不支持符号链接或子模块；未改动公共仓库。')
    runner.run('checkout', '--quiet', '--detach', commit, '--')
    git = GitRepository(destination, settings.repo_allowed_roots)
    git.ensure_unchanged(commit)
    for file in destination.rglob('*'):
        _no_links(file)
        if file.is_file() and file.stat().st_nlink != 1:
            raise failure('PATH_DENIED', '工作副本不得共享可写文件或Git对象。')
    licenses = {e.path: hashlib.sha256((destination / e.path).read_bytes()).hexdigest()
                for e in entries if Path(e.path).name.upper().startswith(('LICENSE', 'COPYING', 'NOTICE'))}
    if not licenses or len(licenses) > 20:
        raise failure('WORKCOPY_LICENSE_REQUIRED', '尚不能确认可保留的许可证材料，请先由管理员核查。')
    return licenses


def create_workcopy(settings, user_id, source_id, body, *, catalog=None):
    from backend.core.github_repository import remove_owned_snapshot
    owned = catalog is None
    catalog = catalog or RepositoryCatalog(settings)
    alias = 'wc_' + hashlib.sha256(f'{source_id}:{body.base_commit}'.encode()).hexdigest()
    key = int.from_bytes(hashlib.sha256(f'workcopy:{user_id}:{alias}'.encode()).digest()[:8], 'big', signed=True)
    root = None
    registration_attempted = False
    try:
        with catalog.engine.connect() as c:
            catalog._identity(c)
            _active(c, user_id)
            if not c.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': key}):
                raise failure('REPOSITORY_BUSY', '同一工作副本正在创建，请稍后重新打开；不会重复创建。')
            c.commit()
            try:
                if source_id not in settings.public_repository_ids:
                    raise failure('REPOSITORY_NOT_FOUND', '该公共仓库已撤销发布，不能新建副本；已有副本可从我的工作副本打开。')
                existing = _row(c, user_id, alias=alias)
                if existing is not None:
                    metadata = validate_workcopy_record(catalog, c, existing, user_id)
                    if metadata.origin.repository_id != source_id or metadata.origin.base_commit != body.base_commit:
                        raise failure('WORKCOPY_INVALID', '已有登记与请求来源不一致；没有覆盖数据。')
                    return {**_view(existing, metadata), 'created': False}
                c.commit()
                with catalog.read_locked(source_id, user_id) as source:
                    if source.record.source_metadata.get('source_kind') != 'public_github':
                        raise failure('WORKCOPY_UNSUPPORTED', '只能从已发布、来源完整的官方固定仓库建立副本。')
                    metadata = GithubSourceMetadata.model_validate(source.record.source_metadata)
                    if metadata.fetched_commit != body.base_commit:
                        raise failure('GITHUB_COMMIT_MISMATCH', '公共仓库固定Commit已变化，请重新读取目录。')
                    git = GitRepository(Path(source.record.root_path), settings.repo_allowed_roots)
                    git.ensure_unchanged(body.base_commit)
                    workspace_id = uuid4()
                    candidate = workcopy_root(settings, user_id, workspace_id)
                    _no_links(candidate)
                    candidate.mkdir(parents=True, exist_ok=False)
                    root = candidate
                    _no_links(root)
                    licenses = _copy_git(settings, git.root, root, body.base_commit)
                    if git.git('ls-tree', '-rz', '--full-tree', body.base_commit) != GitRepository(
                            root, settings.repo_allowed_roots).git('ls-tree', '-rz', '--full-tree', body.base_commit):
                        raise failure('WORKCOPY_INVALID', '副本初始源码树与公共固定版本不一致。')
                    git.ensure_unchanged(body.base_commit)
                url = 'https://github.com/' + metadata.repository_owner + '/' + metadata.repository_name
                provenance = WorkcopyMetadata(workspace_id=workspace_id,
                    origin=WorkcopyOrigin(repository_id=source_id, source_url=url, base_commit=body.base_commit),
                    current_commit=body.base_commit, created_at=datetime.now(timezone.utc), license_hashes=licenses)
                registration_attempted = True
                repo_id = catalog.register(root, alias, user_id, source_url=url,
                    source_metadata=provenance.model_dump(mode='json'))
                root = None  # A registered directory must never be failure-cleaned.
                return {**open_workcopy(settings, user_id, repo_id, catalog=catalog), 'created': True}
            except Exception:
                if root is not None:
                    safe_to_remove = not registration_attempted
                    if registration_attempted:
                        try:
                            c.rollback()
                            safe_to_remove = c.scalar(select(Repository.id).where(Repository.root_path == str(root))) is None
                        except Exception:
                            safe_to_remove = False  # Preserve uncertain committed registrations.
                    if safe_to_remove:
                        remove_owned_snapshot(root, root.parent)
                raise
            finally:
                c.rollback()
                c.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': key})
                c.commit()
    finally:
        if owned:
            catalog.close()


def list_workcopies(settings, user_id):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.engine.connect() as c:
            catalog._identity(c)
            _active(c, user_id)
            rows = c.execute(select(Repository.__table__).where(Repository.owner_id == user_id,
                Repository.source_metadata['source_kind'].astext == 'user_workcopy').order_by(
                Repository.created_at.desc()).limit(300)).mappings()
            return {'items': [_view(row, WorkcopyMetadata.model_validate(row['source_metadata'])) for row in rows]}
    finally:
        catalog.close()


class DraftWrite(ContractModel):
    path: RelativePath
    content: str = Field(max_length=1024*1024)
    expected_commit: CommitSHA
    expected_hash: ContentHash | None


class DraftDelete(ContractModel):
    path: RelativePath
    expected_commit: CommitSHA
    expected_hash: ContentHash


class SaveVersion(ContractModel):
    expected_commit: CommitSHA
    operation_id: UUID
    message: str = Field(min_length=1, max_length=1000)


def local_git(root):
    from backend.core.github_repository import SnapshotGit
    from backend.core.repo_errors import RepositoryError
    class LocalGit(SnapshotGit):
        def run(self, *args, **kwargs):
            try:
                return super().run(*args, **kwargs)
            except RepositoryError as exc:
                if exc.code.startswith('GITHUB_'):
                    raise failure('WORKCOPY_GIT_FAILED', '本地Git操作失败或超出安全上限；请核对版本/文件，已有源码未被重置。') from None
                raise
    runner = LocalGit(Path(root), '127.0.0.1')
    runner.command += ['-c', 'protocol.https.allow=never', '-c', 'protocol.file.allow=never',
                      '-c', 'core.autocrlf=false', '-c', 'core.quotePath=false']
    return runner


@contextmanager
def owner_workcopy(settings, user_id, repo_id):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.engine.connect() as c:
            catalog._identity(c)
            _active(c, user_id)
            row = _row(c, user_id, id=repo_id)
            if row is None or row['source_metadata'].get('source_kind') != 'user_workcopy':
                raise failure('REPOSITORY_NOT_FOUND', '只能访问自己已登记的工作副本。')
            key = int.from_bytes(hashlib.sha256(str(repo_id).encode()).digest()[:8], 'big', signed=True)
            if not c.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': key}):
                raise failure('REPOSITORY_BUSY', '副本正在处理另一个操作，请稍后重试。')
            c.commit()
            try:
                _active(c, user_id)
                row = _row(c, user_id, id=repo_id)
                if row is None:
                    raise failure('REPOSITORY_NOT_FOUND', '工作副本已不可访问。')
                metadata = validate_workcopy_record(catalog, c, row, user_id)
                c.commit()
                yield c, row, metadata, local_git(row['root_path'])
            finally:
                c.rollback()
                c.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': key})
                c.commit()
    finally:
        catalog.close()


def safe_workcopy_file(root, path, metadata, *, write=False):
    from backend.core.test_context import portable_snapshot_path
    path = TypeAdapter(RelativePath).validate_python(path)
    portable_snapshot_path(path)
    denied = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.idea', 'data', 'logs', 'id_rsa', 'id_ed25519'}
    if any(p.lower() in denied or p.lower().startswith('.env') for p in path.split('/')):
        raise failure('PATH_DENIED', '该路径不属于允许的源码文件。')
    if write and (not allowed_file(path) or path in metadata.license_hashes):
        raise failure('PATH_DENIED', '本次仅编辑普通Python/Markdown源码，许可证和其他文件保持只读。')
    root = Path(root)
    target = root / path
    _no_links(target)
    if not target.resolve().is_relative_to(root.resolve()):
        raise failure('PATH_DENIED', '文件路径超出工作副本。')
    parent = root
    for part in path.split('/'):
        if parent.is_dir():
            if any(p.name.casefold() == part.casefold() and p.name != part for p in parent.iterdir()):
                raise failure('PATH_DENIED', '路径大小写必须与实际文件一致。')
        parent = parent / part
    if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
        raise failure('PATH_DENIED', '只允许独立普通文件，不支持目录或共享链接。')
    return target


def workcopy_files(settings, user_id, repo_id):
    with owner_workcopy(settings, user_id, repo_id) as (_, row, metadata, runner):
        items = []; total = 0
        for parent, dirs, files in os.walk(row['root_path'], followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != '.git')
            for directory in dirs:
                _no_links(Path(parent) / directory)
            for name in sorted(files):
                file = Path(parent) / name; _no_links(file)
                path = file.relative_to(row['root_path']).as_posix()
                size = file.stat().st_size; total += size
                if len(items) >= 4000 or total > 32*1024*1024:
                    raise failure('WORKCOPY_LIMIT', '副本超过4000个文件或32MiB源码上限。')
                items.append({'path': path, 'size': size, 'editable': allowed_file(path) and path not in metadata.license_hashes})
        return {'items': items, 'current_commit': metadata.current_commit,
                'dirty': bool(runner.run('status', '--porcelain=v1', '-z', '--untracked-files=all')),
                'pending_save': metadata.pending_save.model_dump(mode='json') if metadata.pending_save else None}


def validate_saved_commit(runner, metadata, commit):
    commit = TypeAdapter(CommitSHA).validate_python(commit)
    runner.run('merge-base', '--is-ancestor', metadata.origin.base_commit, commit)
    runner.run('merge-base', '--is-ancestor', commit, metadata.current_commit)
    return commit


def workcopy_file(settings, user_id, repo_id, path, commit=None):
    with owner_workcopy(settings, user_id, repo_id) as (_, row, metadata, runner):
        target = safe_workcopy_file(row['root_path'], path, metadata)
        if commit:
            commit = validate_saved_commit(runner, metadata, commit)
            entries = runner.run('ls-tree', '-rz', '--full-tree', commit).split(b'\0')
            blobs = {e.split(b'\t', 1)[1].decode(): e.split(b'\t', 1)[0].split()[2].decode()
                     for e in entries if e and e.startswith((b'100644 blob ', b'100755 blob '))}
            if path not in blobs:
                raise failure('WORKCOPY_FILE_NOT_FOUND', '该正式版本中不存在此文件。')
            raw = runner.run('cat-file', 'blob', blobs[path], output_limit=1024*1024)
        else:
            if not target.is_file():
                raise failure('WORKCOPY_FILE_NOT_FOUND', '草稿文件不存在；可显式创建新文件。')
            if target.stat().st_size > 1024*1024:
                raise failure('WORKCOPY_LIMIT', '文本文件上限1MiB。')
            raw = target.read_bytes()
        try:
            content = raw.decode('utf-8')
            if '\0' in content: raise ValueError()
        except (UnicodeError, ValueError):
            raise failure('SOURCE_ENCODING', '只支持不含NUL的UTF-8文本。') from None
        return {'path': path, 'content': content, 'content_hash': hashlib.sha256(raw).hexdigest(),
                'commit': commit, 'current_commit': metadata.current_commit,
                'editable': allowed_file(path) and path not in metadata.license_hashes}


def change_draft(settings, user_id, repo_id, body, delete=False):
    with owner_workcopy(settings, user_id, repo_id) as (_, row, metadata, runner):
        if metadata.pending_save:
            raise failure('WORKCOPY_SAVE_INCOMPLETE', '请先继续完成未结束的版本保存，草稿未被覆盖。')
        if body.expected_commit != metadata.current_commit:
            raise failure('WORKCOPY_CONFLICT', '正式版本已变化，请重新读取后再保存。')
        target = safe_workcopy_file(row['root_path'], body.path, metadata, write=True)
        old = target.read_bytes() if target.is_file() else None
        actual_hash = hashlib.sha256(old).hexdigest() if old is not None else None
        if actual_hash != body.expected_hash:
            raise failure('WORKCOPY_CONFLICT', '文件已被另一页面修改或删除，未覆盖；请重新读取。')
        if delete:
            if old is None: raise failure('WORKCOPY_FILE_NOT_FOUND', '文件不存在。')
            target.unlink()
            return {'path': body.path, 'deleted': True, 'current_commit': metadata.current_commit}
        raw = body.content.encode('utf-8')
        if b'\0' in raw or len(raw) > 1024*1024:
            raise failure('WORKCOPY_LIMIT', '草稿需为不含NUL的UTF-8文本，最多1MiB。')
        count = 0; total = 0
        for parent, dirs, files in os.walk(row['root_path'], followlinks=False):
            dirs[:] = [d for d in dirs if d != '.git']
            for directory in dirs: _no_links(Path(parent) / directory)
            for name in files:
                file = Path(parent)/name; _no_links(file)
                count += 1; total += file.stat().st_size
        if count + (old is None) > 4000 or total - len(old or b'') + len(raw) > 32*1024*1024:
            raise failure('WORKCOPY_LIMIT', '草稿超过副本文件数或总大小限制。')
        target.parent.mkdir(parents=True, exist_ok=True); _no_links(target.parent)
        descriptor, temporary = tempfile.mkstemp(prefix='.devagent-draft-', dir=target.parent)
        temporary = Path(temporary)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            _no_links(target)
            os.replace(temporary, target)
        finally:
            if temporary.exists(): temporary.unlink()
        return {'path': body.path, 'content_hash': hashlib.sha256(raw).hexdigest(), 'current_commit': metadata.current_commit}


@contextmanager
def draft_index(runner, metadata):
    """Git's temporary index includes additions/deletions; no custom Diff algorithm."""
    from backend.core.test_context import portable_snapshot_path
    temporary = tempfile.TemporaryDirectory(prefix='devagent-index-', dir=runner.root/'.git')
    index_directory = Path(temporary.name)
    _no_links(index_directory)
    if index_directory.resolve().parent != (runner.root/'.git').resolve():
        raise failure('PATH_DENIED', 'Temporary Git index escaped its repository.')
    old = runner.environment.get('GIT_INDEX_FILE')
    runner.environment['GIT_INDEX_FILE'] = str(index_directory/'index')
    try:
        runner.run('read-tree', metadata.current_commit)
        raw = runner.run('status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames')
        paths = []
        for entry in raw.split(b'\0'):
            if not entry: continue
            path = TypeAdapter(RelativePath).validate_python(entry[3:].decode('utf-8'))
            portable_snapshot_path(path)
            safe_workcopy_file(runner.root, path, metadata, write=True)
            paths.append(path)
        if len(paths) > 300:
            raise failure('WORKCOPY_LIMIT', '一次保存最多300个Python/Markdown文件。')
        if paths:
            runner.run('add', '--all', '--', *paths)
        yield runner.run('write-tree', output_limit=256).decode().strip()
    finally:
        if old is None: runner.environment.pop('GIT_INDEX_FILE', None)
        else: runner.environment['GIT_INDEX_FILE'] = old
        _no_links(index_directory)
        temporary.cleanup()


def workcopy_diff(settings, user_id, repo_id, base=None, head=None):
    with owner_workcopy(settings, user_id, repo_id) as (_, _, metadata, runner):
        base = validate_saved_commit(runner, metadata, base or metadata.current_commit)
        if head:
            head = validate_saved_commit(runner, metadata, head)
            args = [base, head]
            patch = runner.run('diff', '--no-ext-diff', '--no-textconv', '--no-renames', *args, '--', output_limit=256*1024)
            names = runner.run('diff', '--name-status', '--no-renames', *args, '--').decode('utf-8')
        else:
            if base != metadata.current_commit:
                raise failure('WORKCOPY_CONFLICT', '草稿只能与当前正式版本比较。')
            with draft_index(runner, metadata):
                patch = runner.run('diff', '--cached', '--no-ext-diff', '--no-textconv', '--no-renames', base, '--', output_limit=256*1024)
                names = runner.run('diff', '--cached', '--name-status', '--no-renames', base, '--').decode('utf-8')
        return {'base_commit': base, 'head_commit': head, 'patch': patch.decode('utf-8'), 'changes': names.splitlines()}


def workcopy_versions(settings, user_id, repo_id):
    with owner_workcopy(settings, user_id, repo_id) as (_, _, metadata, runner):
        commits = runner.run('rev-list', '--first-parent', '--max-count=101', metadata.current_commit).decode().splitlines()
        if metadata.origin.base_commit in commits:
            commits = commits[:commits.index(metadata.origin.base_commit)+1]
        more = len(commits) > 100; commits = commits[:100]
        items = []
        for commit in commits:
            raw = runner.run('show', '-s', '--format=%H%x00%P%x00%cI%x00%B', commit, output_limit=65536).decode()
            sha, parents, timestamp, message = raw.split('\0', 3)
            items.append({'commit': sha, 'parents': parents.split(), 'created_at': timestamp, 'message': message.strip()})
        return {'items': items, 'current_commit': metadata.current_commit, 'base_commit': metadata.origin.base_commit, 'has_more': more}


def store_workcopy_metadata(c, row, metadata):
    changed = c.execute(update(Repository).where(Repository.id == row['id'], Repository.owner_id == row['owner_id']).values(
        source_metadata=metadata.model_dump(mode='json'), index_status='not_indexed', updated_at=text('now()')))
    if changed.rowcount != 1:
        raise failure('REPOSITORY_NOT_FOUND', '保存期间仓库归属发生变化。')
    c.commit()


def complete_workcopy_save(c, row, metadata, runner):
    pending = metadata.pending_save
    head = runner.run('rev-parse', '--verify', 'HEAD^{commit}', output_limit=256).decode().strip()
    if head == pending.from_commit:
        with draft_index(runner, metadata) as tree:
            target_tree = runner.run('rev-parse', '--verify', pending.to_commit+'^{tree}', output_limit=256).decode().strip()
            if tree != target_tree:
                raise failure('WORKCOPY_SAVE_INCOMPLETE', '保存中断后文件发生变化，请人工核查；未覆盖任何草稿。')
        runner.run('update-ref', '--no-deref', '--create-reflog', 'HEAD', pending.to_commit, pending.from_commit)
    elif head != pending.to_commit:
        raise failure('WORKCOPY_SAVE_INCOMPLETE', 'Git版本不符合未完成保存记录，禁止自动重置。')
    runner.run('read-tree', pending.to_commit)
    if runner.run('status', '--porcelain=v1', '-z', '--untracked-files=all'):
        raise failure('WORKCOPY_SAVE_INCOMPLETE', '代码与保存版本尚不一致，保留文件等待核查。')
    completed = WorkcopyMetadata.model_validate({**metadata.model_dump(mode='json'),
        'current_commit': pending.to_commit, 'assessment': pending.assessment.model_dump(mode='json'),
        'last_save': pending.model_dump(mode='json'), 'pending_save': None})
    store_workcopy_metadata(c, row, completed)
    return {**_view(row, completed), 'commit': completed.current_commit, 'saved': True}


def save_workcopy_version(settings, user_id, repo_id, body):
    from backend.core.github_repository import snapshot_tree
    from backend.core.repository_assessment import assess_repository
    with owner_workcopy(settings, user_id, repo_id) as (c, row, metadata, runner):
        runner.environment.update(GIT_AUTHOR_NAME='DevAgent', GIT_COMMITTER_NAME='DevAgent',
            GIT_AUTHOR_EMAIL=str(user_id)+'@devagent.invalid', GIT_COMMITTER_EMAIL=str(user_id)+'@devagent.invalid')
        if metadata.pending_save:
            if metadata.pending_save.operation_id != body.operation_id:
                raise failure('WORKCOPY_SAVE_INCOMPLETE', '请使用未完成保存的operation_id继续，原文件仍保留。')
            return complete_workcopy_save(c, row, metadata, runner)
        if metadata.last_save and metadata.last_save.operation_id == body.operation_id:
            return {**_view(row, metadata), 'commit': metadata.current_commit, 'saved': True}
        if body.expected_commit != metadata.current_commit:
            raise failure('WORKCOPY_CONFLICT', '正式版本已变化，没有覆盖历史。')
        if not body.message.strip() or '\0' in body.message:
            raise failure('INVALID_INPUT', '版本说明不能为空或含NUL。')
        with draft_index(runner, metadata) as tree:
            old_tree = runner.run('rev-parse', '--verify', metadata.current_commit+'^{tree}', output_limit=256).decode().strip()
            if tree == old_tree:
                raise failure('WORKCOPY_NO_CHANGES', '没有可保存的修改，不创建虚构版本。')
            commit = runner.run('commit-tree', tree, '-p', metadata.current_commit,
                input_data=body.message.encode('utf-8'), output_limit=256).decode().strip()
        commit = TypeAdapter(CommitSHA).validate_python(commit)
        git = GitRepository(runner.root, settings.repo_allowed_roots)
        assessment = assess_repository(commit, snapshot_tree(runner, commit), git.read_blob)
        pending = WorkcopySave(operation_id=body.operation_id, from_commit=metadata.current_commit,
            to_commit=commit, assessment=assessment)
        metadata = WorkcopyMetadata.model_validate({**metadata.model_dump(mode='json'), 'pending_save': pending.model_dump(mode='json')})
        store_workcopy_metadata(c, row, metadata)
        return complete_workcopy_save(c, row, metadata, runner)
