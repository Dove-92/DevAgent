"""Extend a fresh public demo snapshot; no execution of the intentional faults."""
import json
import subprocess

from backend.config import PROJECT_ROOT
from scripts.prepare_demo_repository import prepare_demo_repository


def prepare_bug_repository():
    root = prepare_demo_repository()
    (root / "faults.py").write_bytes((PROJECT_ROOT / "examples/bug_repo/faults.py").read_bytes())
    args = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={root / '.empty-hooks'}",
            "-c", "user.name=DevAgent Demo", "-c", "user.email=demo@devagent.invalid", "-C", str(root)]
    subprocess.run([*args, "add", "faults.py"], check=True, capture_output=True, timeout=15)
    subprocess.run([*args, "commit", "-qm", "Add public fault diagnosis examples"], check=True, capture_output=True, timeout=15)
    commit = subprocess.run([*args, "rev-parse", "HEAD"], check=True, capture_output=True, text=True, timeout=15).stdout.strip()
    return root, commit


if __name__ == "__main__":
    root, commit = prepare_bug_repository()
    print(json.dumps({"path": str(root), "commit": commit}))
