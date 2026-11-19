"""Reproduce public traceback acceptances with resource recording and timeout supervision."""
import argparse
from datetime import datetime
from getpass import getpass
import json
import os
import re
import sys
from uuid import uuid4

from backend.config import PROJECT_ROOT
from scripts.resource_guard import run_guarded

CASES = ("key_error", "none_value", "index_error", "type_error", "missing_file")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--prefix", default=datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:6])
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args.prefix) or len(set(args.cases)) != len(args.cases):
        parser.error("Use a plain unique evidence prefix and unique cases.")
    os.chdir(PROJECT_ROOT)
    directory = PROJECT_ROOT / "docs/environment_checks"
    for case in args.cases:
        for suffix in ("result.json", "guard.json", "guard.log"):
            if (directory / f"{args.prefix}_{case}_{suffix}").exists():
                parser.error("Evidence exists; choose a new prefix.")
    password = getpass("eduagent_user Owner password (process only): ")
    if not password:
        parser.error("Owner fixture password is required; no permanent account is created.")
    keys = ("DEVAGENT_TEST_OWNER_PASSWORD", "DEVAGENT_RUN_LIVE_BUG_LOCATOR",
            "DEVAGENT_BUG_CASES", "DEVAGENT_BUG_RESULT_NAME")
    previous = {key: os.environ.get(key) for key in keys}
    try:
        os.environ.update(DEVAGENT_TEST_OWNER_PASSWORD=password, DEVAGENT_RUN_LIVE_BUG_LOCATOR="1")
        for case in args.cases:
            os.environ.update(DEVAGENT_BUG_CASES=case, DEVAGENT_BUG_RESULT_NAME=f"{args.prefix}_{case}_result.json")
            result = run_guarded([sys.executable, "-m", "pytest",
                "tests/integration/test_bug_locator_integration.py::test_real_existing_rag_and_deepseek_five_diagnoses",
                "-m", "integration", "-q", "--tb=short"], directory / f"{args.prefix}_{case}_guard.json",
                timeout=360)
            print(json.dumps({"case": case, **result}), flush=True)
            if result["status"] != "passed":
                print("Stopped. Review the result UUID/phase and cleanup status before any retry.")
                return 1
    finally:
        for key, value in previous.items():
            if value is None: os.environ.pop(key, None)
            else: os.environ[key] = value
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
