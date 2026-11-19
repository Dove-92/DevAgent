"""Opt-in live devagent tests. Owner credentials are process-only; fixtures roll back."""

from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import os
from uuid import uuid4

import pytest
from sqlalchemy import Index, MetaData, create_engine, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.db.migrations import create_migration_engine, initialize_devagent_schema, load_migrations, Migration, MigrationError, run_migrations, schema_checksum, validate_privileges
from backend.db.models import Base, Report, Repository, User
from backend.db.session import Database

pytestmark = pytest.mark.integration


@pytest.fixture
def owner_engine():
    password = os.environ.get("DEVAGENT_TEST_OWNER_PASSWORD")
    if not password:
        pytest.skip("Set a process-only owner password to opt into live devagent tests")
    engine = create_migration_engine(get_settings(), "eduagent_user", password)
    try:
        assert run_migrations(engine, check_only=True)["status"] == "already_applied"
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def connection(owner_engine):
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("SET LOCAL search_path TO public,pg_catalog"))
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def user_id(connection):
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        user = User(username="fixture_" + uuid4().hex, password_hash="fixture-not-a-real-login")
        session.add(user)
        session.flush()
        value = user.id
        assert user.is_active and user.created_at.tzinfo is not None
        session.commit()
        return value


def test_actual_application_connection_and_no_ddl_or_journal_access():
    settings = get_settings()
    engine = create_engine(settings.database_url.set(drivername="postgresql+psycopg"), echo=False, hide_parameters=True)
    try:
        with engine.connect() as connection, connection.begin():
            assert connection.execute(text("SELECT current_user")).scalar_one() == "devagent_user"
            assert connection.execute(text("SELECT current_database()")).scalar_one() == "devagent"
            assert connection.execute(text("SELECT count(*) FROM public.users")).scalar_one() >= 0
            for sql in ["SELECT * FROM public.schema_migrations", "CREATE TABLE public.__s0_forbidden(id int)", "CREATE TEMP TABLE __s0_forbidden_temp(id int)", "DELETE FROM public.repositories WHERE false"]:
                with pytest.raises(ProgrammingError) as exc:
                    with connection.begin_nested(): connection.execute(text(sql))
                assert exc.value.orig.sqlstate == "42501"
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_real_async_application_session_and_disposal():
    database=Database(get_settings())
    try:
        async with database.session() as session:
            identity=(await session.execute(text("SELECT current_database(),current_user"))).one()
            assert tuple(identity)==("devagent","devagent_user")
            assert await session.scalar(select(func.count()).select_from(User)) >= 0
    finally:
        await database.aclose()


def test_application_models_and_constraints_in_rollback_transaction(connection, user_id, tmp_path):
    connection.execute(text("SET LOCAL ROLE devagent_user"))
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        repo = Repository(owner_id=user_id, alias="demo", root_path=str(tmp_path))
        session.add(repo);session.flush()
        report = Report(user_id=user_id, repo_id=repo.id, task_type="repo_qa", input={"question": "fixture"})
        session.add(report);session.flush()
        assert repo.index_status == "not_indexed" and report.status == "processing"
        assert isinstance(report.input, dict) and report.created_at.tzinfo is not None
        report.status="done";report.result={"answer":"fixture"};report.finished_at=datetime.now(timezone.utc)
        session.commit()
        assert session.scalar(select(Report).where(Report.id==report.id)).result == {"answer":"fixture"}
        for update in ["status='unknown'", "status='done',result=NULL", "status='failed',error_code=NULL", "status='done',finished_at=NULL", "input='[]'::jsonb"]:
            with pytest.raises(IntegrityError):
                with connection.begin_nested():connection.execute(text(f"UPDATE public.reports SET {update} WHERE id=:id"),{"id":report.id})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():connection.execute(text("UPDATE public.repositories SET index_status='ready',indexed_commit=NULL WHERE id=:id"),{"id":repo.id})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():connection.execute(text("INSERT INTO public.repositories(id,owner_id,alias,root_path) VALUES (:id,:owner,'demo',:path)"),{"id":uuid4(),"owner":user_id,"path":str(tmp_path)})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():connection.execute(text("INSERT INTO public.reports(id,user_id,session_id) VALUES (:id,:owner,:session)"),{"id":uuid4(),"owner":uuid4(),"session":uuid4()})


def test_repeat_migration_preserves_schema_and_permissions(connection):
    before=schema_checksum(connection)
    result=initialize_devagent_schema(connection)
    assert result["status"]=="already_applied" and result["applied_versions"]==[]
    assert schema_checksum(connection)==before
    validate_privileges(connection)


def test_tampered_applied_sql_is_rejected(connection):
    migrations=load_migrations();migrations[0]=replace(migrations[0],checksum="0"*64)
    with pytest.raises(MigrationError,match="changed"):
        initialize_devagent_schema(connection,migrations=migrations)


def test_schema_drift_is_rejected_without_repair(connection):
    with connection.begin_nested() as savepoint:
        connection.execute(text("CREATE INDEX idx_s0_drift_probe ON public.reports(status)"))
        with pytest.raises(MigrationError,match="drifted"):
            initialize_devagent_schema(connection)
        savepoint.rollback()


def test_incremental_upgrade_and_history_are_transactional(connection):
    metadata=MetaData()
    for table in Base.metadata.sorted_tables:table.to_metadata(metadata)
    Index("idx_s0_upgrade_probe",metadata.tables["public.reports"].c.status)
    sql="CREATE INDEX idx_s0_upgrade_probe ON public.reports(status);"
    migrations=load_migrations()+[Migration(2,"fixture_upgrade",sql,hashlib.sha256(sql.encode()).hexdigest())]
    result=initialize_devagent_schema(connection,migrations=migrations,metadata=metadata)
    assert result["applied_versions"]==[2] and result["current_version"]==2
    assert initialize_devagent_schema(connection,check_only=True,migrations=migrations,metadata=metadata)["status"]=="already_applied"
    # The outer fixture rolls back this test-only index and version-2 journal entry.


def test_failed_upgrade_rolls_back_ddl_and_version(connection):
    sql="CREATE INDEX idx_s0_rollback_probe ON public.reports(status); SELECT 1/0;"
    migrations=load_migrations()+[Migration(2,"fixture_failure",sql,hashlib.sha256(sql.encode()).hexdigest())]
    with pytest.raises(DBAPIError):
        with connection.begin_nested():initialize_devagent_schema(connection,migrations=migrations)
    assert connection.execute(text("SELECT max(version) FROM public.schema_migrations")).scalar_one()==1
    assert connection.execute(text("SELECT to_regclass('public.idx_s0_rollback_probe')")).scalar_one() is None
