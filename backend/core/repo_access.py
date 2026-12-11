"""Restricted, read-only Git snapshots and application-role repository metadata."""

import hashlib
import os
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, func, create_engine, insert, select, text, update

from backend.agents.contracts import CommitSHA, RelativePath
from backend.core.exceptions import DevAgentBaseError
from backend.db.models import Repository, User
from pydantic import TypeAdapter


from backend.core.repo_errors import RepositoryError, failure
from backend.core.repository_scoring import enforce_repository_scope


def allowed_file(path: str) -> bool:
    parts = path.lower().split("/")
    denied = {".git", ".venv", "venv", "node_modules", "__pycache__", ".idea", "data", "logs"}
    return (Path(path).suffix.lower() in (".py", ".md")
            and not any(p in denied or p == ".env" or p.startswith(".env.") or p in ("id_rsa", "id_ed25519") for p in parts))


def _no_links(path: Path) -> None:
    for part in (path, *path.parents):
        try:
            reparse = getattr(part.lstat(), "st_file_attributes", 0) & 0x400
        except FileNotFoundError:
            reparse = False
        if part.is_symlink() or reparse:
            raise failure("PATH_DENIED", "Repository links/junctions are not permitted.")


class GitRepository:
    MAX_FILE_BYTES = 1024 * 1024

    def __init__(self, root: Path, allowed_roots):
        if not root.is_absolute():
            raise failure("PATH_DENIED", "An absolute registered repository root is required.")
        _no_links(root)
        self.root = root.resolve(strict=True)
        if not any(self.root.is_relative_to(Path(p).resolve()) for p in allowed_roots):
            raise failure("PATH_DENIED", "Repository is outside the configured allowlist.")
        if not (self.root / ".git").is_dir():
            raise failure("PATH_DENIED", "Only an ordinary local Git repository is supported.")
        _no_links(self.root / ".git")
        if (self.root / ".git/objects/info/alternates").exists():
            raise failure("PATH_DENIED", "External Git object stores are not permitted.")
        keys = self.git("config", "--no-includes", "--local", "--name-only", "--list").decode().splitlines()
        if any(k.lower().startswith(("filter.", "include.", "includeif.")) for k in keys):
            raise failure("PATH_DENIED", "Git filters and included configs are unsupported.")
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()).resolve()
        if common != self.root / ".git":
            raise failure("PATH_DENIED", "External/worktree Git directories are unsupported.")

    def git(self, *args, max_bytes=10 * 1024 * 1024) -> bytes:
        fixed = {
            ("config", "--no-includes", "--local", "--name-only", "--list"),
            ("rev-parse", "--path-format=absolute", "--git-common-dir"),
            ("rev-parse", "--verify", "HEAD^{commit}"),
            ("status", "--porcelain=v1", "-z", "--untracked-files=all"),
        }
        object_read = (len(args) == 4 and args[:3] == ("ls-tree", "-rz", "--full-tree")
                       or len(args) == 3 and args[0] == "cat-file" and args[1] in ("-s", "blob"))
        if args not in fixed:
            if not object_read:
                raise failure("GIT_OPERATION_DENIED", "Only fixed read-only Git operations are permitted.")
            TypeAdapter(CommitSHA).validate_python(args[-1])
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
        try:
            result = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(self.root), *args],
                                    capture_output=True, timeout=15, env=env)
        except (OSError, subprocess.TimeoutExpired):
            raise failure("GIT_UNAVAILABLE", "Read-only Git operation failed.") from None
        if result.returncode or len(result.stdout) > max_bytes:
            raise failure("GIT_UNAVAILABLE", "Git operation failed or exceeded its output limit.")
        return result.stdout

    def clean_head(self) -> str:
        if self.git("status", "--porcelain=v1", "-z", "--untracked-files=all"):
            raise failure("DIRTY_REPOSITORY", "Commit or remove worktree changes before indexing/querying.")
        commit = self.git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        return TypeAdapter(CommitSHA).validate_python(commit)

    def ensure_unchanged(self, commit: str):
        if self.clean_head() != commit:
            raise failure("REPOSITORY_CHANGED", "Repository HEAD changed; reindex before querying.")

    def files(self, commit: str) -> dict[str, str]:
        TypeAdapter(CommitSHA).validate_python(commit)
        result = {}
        for entry in self.git("ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
            if not entry:
                continue
            info, raw_path = entry.split(b"\t", 1)
            mode, kind, blob = info.decode().split()
            path = raw_path.decode("utf-8")
            TypeAdapter(RelativePath).validate_python(path)
            if len(path.encode()) > 1024:
                raise failure("INDEX_LIMIT", "Repository path exceeds the collection byte limit.")
            if mode in ("100644", "100755") and kind == "blob" and allowed_file(path):
                _no_links(self.root / path)
                result[path] = blob
        if len(result) > 300:
            raise failure("INDEX_LIMIT", "First-version indexing is limited to 300 Python/Markdown files.")
        return result

    def read_blob(self, blob: str) -> str:
        TypeAdapter(CommitSHA).validate_python(blob)
        size = int(self.git("cat-file", "-s", blob).strip())
        if size > self.MAX_FILE_BYTES:
            raise failure("INDEX_LIMIT", "A source file exceeds 1 MiB.")
        try:
            data = self.git("cat-file", "blob", blob, max_bytes=self.MAX_FILE_BYTES)
            value = data.decode("utf-8").replace("\r\n", "\n")
            if "\x00" in value:
                raise ValueError()
            return value
        except (UnicodeError, ValueError):
            raise failure("SOURCE_ENCODING", "Only UTF-8 text without NUL is supported.") from None


def source_repository(record, settings, commit=None, *, legacy_git=None):
    """Workcopies read immutable saved Git objects, never their editable working tree."""
    if (getattr(record, 'source_metadata', {}) or {}).get('source_kind') != 'user_workcopy':
        return (legacy_git or GitRepository)(Path(record.root_path), settings.repo_allowed_roots)
    from backend.core.repository_assessment import WorkcopyMetadata
    from backend.core.workcopies import local_git, validate_saved_commit
    metadata = WorkcopyMetadata.model_validate(record.source_metadata)
    commit = commit or metadata.current_commit
    try:
        validate_saved_commit(local_git(Path(record.root_path)), metadata, commit)
    except (ValueError, RepositoryError):
        raise failure('WORKCOPY_COMMIT_MISMATCH', '指定Commit不可用或不属于本工作副本的正式版本；未读取草稿或其他仓库。') from None

    class SavedGitRepository(GitRepository):
        def files(self, expected):
            if expected != commit:
                raise failure('WORKCOPY_COMMIT_MISMATCH', '源码读取不能偏离任务的固定正式版本。')
            return super().files(expected)

        def clean_head(self):
            self.files(commit)  # Missing/corrupted objects fail closed, without consulting drafts.
            return commit

        def ensure_unchanged(self, expected):
            if expected != commit:
                raise failure('WORKCOPY_COMMIT_MISMATCH', '任务与固定正式版本不一致。')
            self.clean_head()

    return SavedGitRepository(Path(record.root_path), settings.repo_allowed_roots)


@dataclass(frozen=True)
class RepositoryRecord:
    id: UUID
    owner_id: UUID
    root_path: str
    index_status: str
    indexed_commit: str | None
    source_metadata: dict = field(default_factory=dict)


class RepositorySession:
    def __init__(self, connection, record):
        self.connection, self.record = connection, record

    def set_status(self, status: str, commit: str | None = None, error: str | None = None):
        result = self.connection.execute(update(Repository).where(Repository.id == self.record.id, Repository.owner_id == self.record.owner_id).values(
            index_status=status, indexed_commit=commit, indexed_at=text("now()") if status == "ready" else None,
            last_error_code=error, updated_at=text("now()")))
        if result.rowcount != 1:
            raise failure("REPOSITORY_NOT_FOUND", "Repository disappeared while updating index state.")
        self.connection.commit()


def readable_repository_condition(user_id, settings):
    """Only trusted server configuration can widen source reads, never report ownership."""
    active = select(User.id).where(User.id == user_id, User.is_active.is_(True)).exists()
    return and_(active, or_(Repository.owner_id == user_id,
                           and_(Repository.id.in_(settings.public_repository_ids), non_workcopy_condition())))


def non_workcopy_condition():
    return func.coalesce(Repository.source_metadata['source_kind'].astext, '') != 'user_workcopy'


@dataclass(frozen=True)
class ReadOnlyRepositorySession:
    record: RepositoryRecord


class RepositoryCatalog:
    """Same Settings/SQLAlchemy configuration as S0; never uses owner credentials."""
    def __init__(self, settings, *, engine=None):
        if settings.db_name != "devagent" or settings.db_user != "devagent_user":
            raise failure("DATABASE_TARGET", "Only the application database role is supported.")
        self.settings = settings
        self.engine = engine or create_engine(settings.database_url.set(drivername="postgresql+psycopg"),
            pool_size=2, max_overflow=0, pool_pre_ping=True, echo=False, hide_parameters=True)

    @staticmethod
    def _identity(connection):
        if tuple(connection.execute(text("SELECT current_database(),current_user")).one()) != ("devagent", "devagent_user"):
            raise failure("DATABASE_TARGET", "Unexpected database or runtime role.")

    def register(self, root: Path, alias: str, owner_id: UUID, *, source_url=None, source_metadata=None, commit=None) -> UUID:
        GitRepository(root, self.settings.repo_allowed_roots).clean_head()
        if commit is not None:
            if source_url is None or source_metadata is not None:
                raise failure('INVALID_INPUT', 'Fixed-Commit registration requires a source URL and backend-generated metadata.')
            from backend.core.github_repository import inspect_local_snapshot
            source_metadata = inspect_local_snapshot(self.settings, root, source_url, commit).model_dump(mode='json')
        values={}
        if source_url is not None or source_metadata is not None:
            from backend.core.github_repository import normalize_github_url
            from backend.core.repository_assessment import GithubSourceMetadata
            source_url=normalize_github_url(source_url)
            if (source_metadata or {}).get('source_kind') == 'user_workcopy':
                from backend.core.workcopies import validate_workcopy_path
                from backend.core.repository_assessment import WorkcopyMetadata
                metadata=WorkcopyMetadata.model_validate(source_metadata)
                validate_workcopy_path(self.settings, root, owner_id, metadata)
                if source_url != metadata.origin.source_url:
                    raise failure('WORKCOPY_INVALID','Workcopy source URL does not match its origin.')
                expected_commit=metadata.current_commit
            else:
                metadata=GithubSourceMetadata.model_validate(source_metadata)
                if source_url!='https://github.com/'+metadata.repository_owner+'/'+metadata.repository_name:
                    raise failure('GITHUB_COMMIT_MISMATCH','Source identity does not match snapshot provenance.')
                expected_commit=metadata.fetched_commit
            if GitRepository(root,self.settings.repo_allowed_roots).clean_head()!=expected_commit:
                raise failure('GITHUB_COMMIT_MISMATCH','Registration must match the acquired snapshot.')
            values={'source_url':source_url,'source_metadata':metadata.model_dump(mode='json')}
        if not alias.strip() or len(alias) > 80:
            raise failure("INVALID_INPUT", "A repository alias of 1–80 characters is required.")
        with self.engine.connect() as c:
            self._identity(c)
            if c.scalar(select(User.id).where(User.id == owner_id,User.is_active.is_(True))) is None:
                raise failure("USER_NOT_INITIALIZED", "Initialize your demo account with the existing interactive command first.")
            identity = uuid4()
            c.execute(insert(Repository).values(id=identity, owner_id=owner_id, alias=alias, root_path=str(root.resolve()),**values))
            c.commit()
            return identity

    @contextmanager
    def locked(self, repo_id: UUID, owner_id: UUID):
        """Owner management lock, including indexing; publication grants no write access."""
        with self._locked(repo_id, owner_id, read_only=False) as session:
            yield session

    @contextmanager
    def read_locked(self, repo_id: UUID, user_id: UUID):
        with self._locked(repo_id, user_id, read_only=True) as session:
            yield session

    @contextmanager
    def _locked(self, repo_id, user_id, *, read_only):
        def permission():
            if read_only:
                return readable_repository_condition(user_id, self.settings)
            return and_(Repository.owner_id == user_id, select(User.id).where(
                User.id == user_id, User.is_active.is_(True)).exists())
        with self.engine.connect() as c:
            self._identity(c)
            row = c.execute(select(Repository.id, Repository.owner_id, Repository.root_path, Repository.index_status,
                                   Repository.indexed_commit,Repository.source_metadata).where(Repository.id == repo_id, permission())).mappings().one_or_none()
            if row is None:
                raise failure("REPOSITORY_NOT_FOUND", "Repository is unavailable to this user.")
            enforce_repository_scope(row['source_metadata'], allow_workcopy_read=read_only)
            lock_key = int.from_bytes(hashlib.sha256(str(repo_id).encode()).digest()[:8], "big", signed=True)
            acquired = c.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key})
            c.commit()
            if not acquired:
                raise failure("REPOSITORY_BUSY", "Repository indexing/querying is already active.")
            try:
                row = c.execute(select(Repository.id, Repository.owner_id, Repository.root_path, Repository.index_status,
                    Repository.indexed_commit,Repository.source_metadata).where(Repository.id == repo_id, permission())).mappings().one_or_none()
                if row is None:
                    raise failure("REPOSITORY_NOT_FOUND", "Repository is unavailable to this user.")
                enforce_repository_scope(row['source_metadata'], allow_workcopy_read=read_only)
                if row['source_metadata'].get('source_kind') == 'user_workcopy':
                    from backend.core.workcopies import validate_workcopy_record
                    validate_workcopy_record(self, c, row, user_id)
                c.commit()
                record = RepositoryRecord(**row)
                yield ReadOnlyRepositorySession(record) if read_only else RepositorySession(c, record)
            finally:
                c.rollback()
                c.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})
                c.commit()

    def close(self):
        self.engine.dispose()
