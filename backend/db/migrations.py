"""Small, transactional, forward-only SQL migrations. Never run at app startup."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, create_engine, func, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateTable

from backend.config import PROJECT_ROOT, Settings
from backend.db.models import Base

MIGRATIONS_DIR = PROJECT_ROOT / "scripts" / "migrations"
BUSINESS_TABLES = ("users", "repositories", "reports")
_ADVISORY_KEY = 0x4445564147454E54
_journal = Table(
    "schema_migrations", MetaData(schema="public"),
    Column("version", Integer, primary_key=True),
    Column("name", String(128), nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("schema_checksum", String(64), nullable=False),
    Column("applied_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


class MigrationError(RuntimeError):
    """Safe operator-facing failure; do not include credentials or raw driver errors."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = re.fullmatch(r"([0-9]{3})_([a-z0-9_]+)\.sql", path.name)
        if not match or path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
            raise MigrationError("Invalid migration filename or path.")
        content = path.read_bytes()
        migrations.append(Migration(int(match[1]), match[2], content.decode("utf-8"), hashlib.sha256(content).hexdigest()))
    if not migrations or [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("Migration versions must start at 001 and be contiguous and unique.")
    return migrations


def create_migration_engine(settings: Settings, admin_user: str, password: str) -> Engine:
    if settings.db_name != "devagent" or admin_user != "eduagent_user":
        raise MigrationError("Migrations require devagent and its approved owner eduagent_user.")
    return create_engine(
        settings.database_url.set(drivername="postgresql+psycopg", username=admin_user, password=password),
        poolclass=NullPool, echo=False, hide_parameters=True,
    )


def validate_context(connection: Connection) -> None:
    row = connection.execute(text(
        "SELECT current_database() AS database,current_user AS actor,pg_get_userbyid(datdba) AS owner "
        "FROM pg_database WHERE datname=current_database()"
    )).mappings().one()
    if row["database"] != "devagent" or row["owner"] != "eduagent_user" or row["actor"] != row["owner"]:
        raise MigrationError("Wrong database, owner or migration role; no DDL is allowed.")
    if not connection.execute(text("SELECT has_schema_privilege(current_user,'public','CREATE')")).scalar_one():
        raise MigrationError("The database owner lacks public schema CREATE; privileges were not changed.")
    flags = connection.execute(text(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit "
        "FROM pg_roles WHERE rolname='devagent_user'"
    )).one_or_none()
    if flags is None or any(flags):
        raise MigrationError("Unexpected application role privileges; stopped without changing roles.")
    if connection.execute(text(
        "SELECT has_schema_privilege('devagent_user','public','CREATE') "
        "OR has_database_privilege('devagent_user','devagent','CREATE') "
        "OR has_database_privilege('devagent_user','devagent','TEMPORARY')"
    )).scalar_one():
        raise MigrationError("Application role has unexpected DDL/TEMP privileges.")
    if not connection.execute(text(
        "SELECT has_schema_privilege('devagent_user','public','USAGE') "
        "AND has_database_privilege('devagent_user','devagent','CONNECT')"
    )).scalar_one():
        raise MigrationError("Application role lacks its required CONNECT/USAGE privileges.")
    if connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname='devagent_user'))"
    )).scalar_one():
        raise MigrationError("Unexpected application role membership.")


def schema_snapshot(connection: Connection) -> dict:
    """Stable structural fingerprint; excludes business rows and the journal itself."""
    inspector = inspect(connection)
    snapshot = {}
    for name in BUSINESS_TABLES:
        if not inspector.has_table(name, schema="public"):
            continue
        columns = inspector.get_columns(name, schema="public")
        snapshot[name] = {
            "columns": [{"name": c["name"], "type": str(c["type"].compile(dialect=connection.dialect)), "nullable": c["nullable"], "default": c["default"]} for c in columns],
            "constraints": [dict(r) for r in connection.execute(text(
                "SELECT conname,pg_get_constraintdef(oid,true) AS definition FROM pg_constraint "
                "WHERE conrelid=to_regclass(:name) ORDER BY conname"
            ), {"name": f"public.{name}"}).mappings()],
            "indexes": [dict(r) for r in connection.execute(text(
                "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' AND tablename=:name ORDER BY indexname"
            ), {"name": name}).mappings()],
        }
    return snapshot


def schema_checksum(connection: Connection) -> str:
    return hashlib.sha256(json.dumps(schema_snapshot(connection), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_models(connection: Connection, metadata: MetaData = Base.metadata) -> None:
    inspector = inspect(connection)
    for name in BUSINESS_TABLES:
        table = metadata.tables[f"public.{name}"]
        if not inspector.has_table(name, schema="public"):
            raise MigrationError("A required business table is missing.")
        columns = {c["name"]: c for c in inspector.get_columns(name, schema="public")}
        if set(columns) != set(table.columns.keys()):
            raise MigrationError("Database columns differ from the current models.")
        for expected in table.columns:
            actual = columns[expected.name]
            if actual["nullable"] != expected.nullable or str(actual["type"].compile(dialect=connection.dialect)) != str(expected.type.compile(dialect=connection.dialect)):
                raise MigrationError("Database column types/nullability differ from the current models.")
        if inspector.get_pk_constraint(name, schema="public")["constrained_columns"] != [c.name for c in table.primary_key]:
            raise MigrationError("Database primary key differs from the current models.")
        expected_fks = {(tuple(c.name for c in fk.columns), fk.referred_table.name, tuple(e.column.name for e in fk.elements), fk.ondelete) for fk in table.foreign_key_constraints}
        actual_fks = {(tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]), fk["options"].get("ondelete")) for fk in inspector.get_foreign_keys(name, schema="public")}
        if expected_fks != actual_fks:
            raise MigrationError("Database foreign keys differ from the current models.")
        expected_checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
        if expected_checks != {c["name"] for c in inspector.get_check_constraints(name, schema="public")}:
            raise MigrationError("Database check constraints differ from the current models.")
        expected_unique = {c.name: tuple(col.name for col in c.columns) for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
        if expected_unique != {c["name"]: tuple(c["column_names"]) for c in inspector.get_unique_constraints(name, schema="public")}:
            raise MigrationError("Database unique constraints differ from the current models.")
        actual_indexes = {i["name"] for i in inspector.get_indexes(name, schema="public") if not i.get("duplicates_constraint")}
        if actual_indexes != {i.name for i in table.indexes}:
            raise MigrationError("Database indexes differ from the current models.")


def validate_privileges(connection: Connection) -> None:
    for table in BUSINESS_TABLES:
        allowed = {"SELECT"} if table == "users" else {"SELECT", "INSERT", "UPDATE"}
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            actual = connection.execute(text("SELECT has_table_privilege('devagent_user',:table,:privilege)"), {"table": f"public.{table}", "privilege": privilege}).scalar_one()
            if actual != (privilege in allowed):
                raise MigrationError("Application table permissions differ from the approved minimum.")
    if connection.execute(text("SELECT has_table_privilege('devagent_user','public.schema_migrations','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')")).scalar_one():
        raise MigrationError("Application role must not access the migration journal.")


def initialize_devagent_schema(
    connection: Connection, *, check_only: bool = False,
    migrations: list[Migration] | None = None, metadata: MetaData = Base.metadata,
) -> dict:
    """Caller supplies one transaction; errors must roll it back in full."""
    if not connection.in_transaction():
        raise MigrationError("An explicit transaction is required.")
    validate_context(connection)  # Must precede locks, CREATE and every migration file.
    connection.execute(text("SET LOCAL search_path TO public,pg_catalog"))
    if not check_only:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ADVISORY_KEY})
        connection.execute(text("SET LOCAL statement_timeout='30s'"))
        connection.execute(text("SET LOCAL lock_timeout='5s'"))
    migrations = load_migrations() if migrations is None else migrations
    if not migrations or [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("Invalid migration sequence.")
    inspector = inspect(connection)
    journal_exists = inspector.has_table("schema_migrations", schema="public")
    applied = []
    if journal_exists:
        journal_owner = connection.execute(text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='public.schema_migrations'::regclass")).scalar_one()
        if journal_owner != "eduagent_user":
            raise MigrationError("Unexpected migration journal owner.")
        if {c["name"] for c in inspector.get_columns("schema_migrations", schema="public")} != set(_journal.columns.keys()):
            raise MigrationError("Unexpected migration journal structure.")
        applied = list(connection.execute(text("SELECT version,name,checksum,schema_checksum FROM public.schema_migrations ORDER BY version")).mappings())
    if [r["version"] for r in applied] != list(range(1, len(applied) + 1)) or len(applied) > len(migrations):
        raise MigrationError("Migration history is incomplete or newer than these scripts.")
    for row, migration in zip(applied, migrations):
        if row["checksum"] != migration.checksum or row["name"] != migration.name:
            raise MigrationError("An applied migration file was changed; append a new version instead.")
    if applied:
        if schema_checksum(connection) != applied[-1]["schema_checksum"]:
            raise MigrationError("Recorded database structure has drifted; no upgrade was executed.")
        validate_privileges(connection)
    elif any(inspector.has_table(name, schema="public") for name in BUSINESS_TABLES):
        raise MigrationError("Unmanaged or partial business tables already exist; stopped without adopting/replacing them.")
    pending = migrations[len(applied):]
    if check_only:
        if not pending:
            validate_models(connection, metadata)
        return {"status": "pending" if pending else "already_applied", "current_version": len(applied), "pending_versions": [m.version for m in pending]}
    if not journal_exists:
        connection.execute(CreateTable(_journal))
        connection.execute(text("REVOKE ALL ON TABLE public.schema_migrations FROM PUBLIC,devagent_user"))
    for migration in pending:
        connection.exec_driver_sql(migration.sql)
        connection.execute(text(
            "INSERT INTO public.schema_migrations(version,name,checksum,schema_checksum) VALUES (:version,:name,:checksum,:schema_checksum)"
        ), {"version": migration.version, "name": migration.name, "checksum": migration.checksum, "schema_checksum": schema_checksum(connection)})
    validate_models(connection, metadata)
    validate_privileges(connection)
    return {"status": "applied" if pending else "already_applied", "current_version": len(migrations), "applied_versions": [m.version for m in pending], "schema_checksum": schema_checksum(connection)}


def run_migrations(engine: Engine, *, check_only: bool = False) -> dict:
    with engine.begin() as connection:
        if check_only:
            connection.execute(text("SET TRANSACTION READ ONLY"))
        return initialize_devagent_schema(connection, check_only=check_only)
