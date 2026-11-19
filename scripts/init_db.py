"""Explicit migrations: python -m scripts.init_db --admin-user eduagent_user [--check]."""

import argparse
from getpass import getpass
import json

from sqlalchemy.exc import SQLAlchemyError

from backend.config import get_settings
from backend.db.migrations import MigrationError, create_migration_engine, run_migrations


def main() -> int:
    parser = argparse.ArgumentParser(description="Owner-only DevAgent migrations; no reset or downgrade")
    parser.add_argument("--admin-user", required=True, choices=["eduagent_user"])
    parser.add_argument("--check", action="store_true", help="Read-only version/structure/permission check")
    args = parser.parse_args()
    engine = None
    try:
        password = getpass("Database owner password (not stored): ")
        engine = create_migration_engine(get_settings(), args.admin_user, password)
        result = run_migrations(engine, check_only=args.check)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except MigrationError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}))
        return 1
    except SQLAlchemyError as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__, "sqlstate": getattr(getattr(exc, "orig", None), "sqlstate", None)}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
