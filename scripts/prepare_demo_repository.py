"""Create a new ignored Git snapshot from public demo files; never overwrite."""

import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

from backend.config import PROJECT_ROOT


def prepare_demo_repository(base=None):
    base = base or PROJECT_ROOT / "data/repositories"
    from backend.core.repo_access import _no_links
    _no_links(Path(base))
    base = Path(base).resolve()
    root = base / ("demo-" + uuid4().hex)
    root.mkdir(parents=True, exist_ok=False)
    for name in ("accounts.py", "retry_policy.py", "README.md"):
        (root / name).write_bytes((PROJECT_ROOT / "examples/demo_repo" / name).read_bytes())
    empty_hooks = root / ".empty-hooks"
    empty_hooks.mkdir()
    (root / ".gitignore").write_text(".empty-hooks/\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    def git(*args):
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={empty_hooks}",
                        "-c", "user.name=DevAgent Demo", "-c", "user.email=demo@devagent.invalid", "-C", str(root), *args],
                       check=True, capture_output=True, env=env, timeout=15)
    git("init", "-q")
    git("add", "--all")
    git("commit", "-qm", "Public synthetic Repo QA example")
    return root


if __name__ == "__main__":
    print(json.dumps({"path": str(prepare_demo_repository())}, ensure_ascii=False))
