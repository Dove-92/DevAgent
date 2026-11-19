"""Restricted, read-only Git snapshots and application-role repository metadata."""

import hashlib
import os
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine, insert, select, text, update

from backend.agents.contracts import CommitSHA, RelativePath
from backend.core.exceptions import DevAgentBaseError
from backend.db.models import Repository, User
from pydantic import TypeAdapter


from backend.core.repo_errors import RepositoryError, failure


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


@dataclass(frozen=True)
class RepositoryRecord:
    id: UUID
    owner_id: UUID
    root_path: str
    index_status: str
    indexed_commit: str | None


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

    def register(self, root: Path, alias: str, owner_id: UUID) -> UUID:
        GitRepository(root, self.settings.repo_allowed_roots).clean_head()
        if not alias.strip() or len(alias) > 80:
            raise failure("INVALID_INPUT", "A repository alias of 1–80 characters is required.")
        with self.engine.connect() as c:
            self._identity(c)
            if c.scalar(select(User.id).where(User.id == owner_id)) is None:
                raise failure("USER_NOT_INITIALIZED", "Initialize your demo account with the existing interactive command first.")
            identity = uuid4()
            c.execute(insert(Repository).values(id=identity, owner_id=owner_id, alias=alias, root_path=str(root.resolve())))
            c.commit()
            return identity

    @contextmanager
    def locked(self, repo_id: UUID, owner_id: UUID):
        with self.engine.connect() as c:
            self._identity(c)
            row = c.execute(select(Repository.id, Repository.owner_id, Repository.root_path, Repository.index_status,
                                   Repository.indexed_commit).where(Repository.id == repo_id, Repository.owner_id == owner_id)).mappings().one_or_none()
            if row is None:
                raise failure("REPOSITORY_NOT_FOUND", "Repository is unavailable to this user.")
            lock_key = int.from_bytes(hashlib.sha256(str(repo_id).encode()).digest()[:8], "big", signed=True)
            acquired = c.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key})
            c.commit()
            if not acquired:
                raise failure("REPOSITORY_BUSY", "Repository indexing/querying is already active.")
            try:
                row = c.execute(select(Repository.id, Repository.owner_id, Repository.root_path, Repository.index_status,
                    Repository.indexed_commit).where(Repository.id == repo_id, Repository.owner_id == owner_id)).mappings().one_or_none()
                if row is None:
                    raise failure("REPOSITORY_NOT_FOUND", "Repository is unavailable to this user.")
                c.commit()
                yield RepositorySession(c, RepositoryRecord(**row))
            finally:
                c.rollback()
                c.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})
                c.commit()

    def close(self):
        self.engine.dispose()
