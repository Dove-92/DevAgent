"""One-time account initialization with interactive, temporary owner credentials."""

import argparse
from getpass import getpass
import json
from uuid import uuid4

from sqlalchemy import func, insert, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from backend.config import get_settings
from backend.core.auth import hash_password, normalize_username
from backend.core.exceptions import InvalidInputError
from backend.db.migrations import MigrationError, create_migration_engine, initialize_devagent_schema
from backend.db.models import User


class DemoAccountExistsError(RuntimeError):
    pass


def create_demo_user(connection: Connection, username: str, password: str) -> dict:
    if not connection.in_transaction():
        raise MigrationError("Account initialization requires an explicit transaction.")
    status = initialize_devagent_schema(connection, check_only=True)
    if status["status"] != "already_applied":
        raise MigrationError("Apply pending schema migrations before account initialization.")
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 0x44455655534552})
    if connection.scalar(select(func.count()).select_from(User)):
        raise DemoAccountExistsError("Initial account already exists; no account or password was changed.")
    username = normalize_username(username)
    password_hash = hash_password(password)
    user_id = uuid4()
    connection.execute(insert(User).values(id=user_id, username=username, password_hash=password_hash))
    return {"user_id": str(user_id), "username": username}


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize one demo account; passwords are prompted, never stored")
    parser.add_argument("--admin-user", required=True, choices=["eduagent_user"])
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    engine = None
    try:
        username = normalize_username(args.username)
        owner_password = getpass("Database owner password (not stored): ")
        password = getpass("New demo password (12-72 UTF-8 bytes): ")
        confirmation = getpass("Confirm demo password: ")
        if password != confirmation:
            raise InvalidInputError("Passwords do not match.")
        engine = create_migration_engine(get_settings(), args.admin_user, owner_password)
        with engine.begin() as connection:
            result = create_demo_user(connection, username, password)
        print(json.dumps({"status": "created", **result}, ensure_ascii=False))
        return 0
    except (MigrationError, DemoAccountExistsError, InvalidInputError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, ensure_ascii=False))
        return 1
    except SQLAlchemyError as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
