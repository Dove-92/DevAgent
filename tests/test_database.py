import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import URL
from sqlalchemy.schema import CreateIndex
from sqlalchemy.dialects.postgresql import dialect

from backend.db import migrations, session as sessions
from backend.db.models import Base, Repository
from backend.core.exceptions import InvalidInputError


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("Database unit tests must not connect to services")
    # Block database constructors, not Windows asyncio's local socketpair.
    monkeypatch.setattr(migrations, "create_engine", deny)
    monkeypatch.setattr(sessions, "create_async_engine", deny)


def test_model_contract_and_descending_report_indexes(tmp_path):
    assert {t.name for t in Base.metadata.sorted_tables} == {"users", "repositories", "reports"}
    assert all(c.type.timezone for t in Base.metadata.tables.values() for c in t.columns if c.name.endswith("_at"))
    reports = Base.metadata.tables["public.reports"]
    assert not reports.c.input.nullable and reports.c.result.type.none_as_null
    assert all(fk.ondelete == "RESTRICT" for table in Base.metadata.tables.values() for fk in table.foreign_key_constraints)
    assert all("created_at DESC" in str(CreateIndex(i).compile(dialect=dialect())) for i in reports.indexes)
    repo = Repository(root_path=str(tmp_path / ".." / tmp_path.name))
    assert repo.root_path == str(tmp_path.resolve())
    with pytest.raises(ValueError, match="absolute"):
        Repository(root_path="relative/repo")


def test_numbered_migrations_and_byte_checksum(tmp_path):
    data = b"SELECT 1;\n"
    (tmp_path / "001_initial.sql").write_bytes(data)
    loaded = migrations.load_migrations(tmp_path)
    assert loaded[0].version == 1 and loaded[0].name == "initial"
    assert loaded[0].checksum == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("names", [[], ["002_gap.sql"], ["001_a.sql", "001_b.sql"], ["not_versioned.sql"]])
def test_invalid_migration_sequence_rejected(tmp_path, names):
    for name in names:
        (tmp_path / name).write_text("SELECT 1", encoding="utf-8")
    with pytest.raises(migrations.MigrationError):
        migrations.load_migrations(tmp_path)


class Result:
    def __init__(self, value): self.value = value
    def mappings(self): return self
    def one(self): return self.value
    def scalar_one(self): return self.value
    def one_or_none(self): return self.value


class ContextConnection:
    def __init__(self, **changes):
        self.row = dict(database="devagent", actor="eduagent_user", owner="eduagent_user")
        self.row.update(changes)
        self.sql = []

    def execute(self, statement, *args):
        query = str(statement)
        self.sql.append(query)
        if "current_database() AS database" in query: return Result(self.row)
        if "SELECT EXISTS" in query: return Result(False)
        if "FROM pg_roles WHERE rolname='devagent_user'" in query: return Result((False,) * 6)
        if "OR has_database_privilege" in query: return Result(False)
        return Result(True)


@pytest.mark.parametrize("changes", [{"database": "eduagent"}, {"owner": "another_owner"}, {"actor": "devagent_user"}])
def test_wrong_database_owner_or_actor_rejected_before_ddl(changes):
    connection = ContextConnection(**changes)
    with pytest.raises(migrations.MigrationError, match="Wrong database"):
        migrations.validate_context(connection)
    assert all(query.startswith("SELECT") for query in connection.sql)


def test_owner_context_accepted():
    migrations.validate_context(ContextConnection())


def test_explicit_transaction_required():
    with pytest.raises(migrations.MigrationError, match="explicit transaction"):
        migrations.initialize_devagent_schema(SimpleNamespace(in_transaction=lambda: False))


def test_application_cannot_create_migration_engine():
    with pytest.raises(migrations.MigrationError):
        migrations.create_migration_engine(SimpleNamespace(db_name="devagent"), "devagent_user", "unused")


def test_application_session_refuses_owner_or_original_database():
    for database, user in [("eduagent", "devagent_user"), ("devagent", "eduagent_user")]:
        with pytest.raises(InvalidInputError):
            sessions.Database(SimpleNamespace(db_name=database, db_user=user))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, ValueError, asyncio.CancelledError])
async def test_lazy_sessions_commit_rollback_and_close(monkeypatch, failure):
    events = []

    class Engine:
        async def dispose(self): events.append("dispose")

    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): events.append("session_closed")
        async def commit(self): events.append("commit")
        async def rollback(self): events.append("rollback")

    def create_engine(url, **options):
        assert url.database == "devagent" and url.username == "devagent_user"
        assert options["hide_parameters"] and not options["echo"]
        events.append("engine_created_without_connection")
        return Engine()

    monkeypatch.setattr(sessions, "create_async_engine", create_engine)
    monkeypatch.setattr(sessions, "async_sessionmaker", lambda engine, **kw: Session)
    database = sessions.Database(SimpleNamespace(db_name="devagent", db_user="devagent_user", database_url=URL.create("postgresql+asyncpg", username="devagent_user", database="devagent")))

    async def use():
        async with database.session():
            if failure: raise failure()

    if failure:
        with pytest.raises(failure): await use()
        assert "rollback" in events and "commit" not in events
    else:
        await use()
        assert "commit" in events and "rollback" not in events
    await database.aclose()
    assert events[-2:] == ["session_closed", "dispose"]
