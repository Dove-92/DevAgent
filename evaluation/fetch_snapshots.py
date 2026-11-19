"""Fetch only the three public SHAs in the frozen dataset; never run project code."""
import re
import subprocess

from evaluation.runner import DATA, ROOT, dataset, snapshot


def main():
    allowed = (ROOT / "data/repositories").resolve()
    for entry in dataset()["repositories"][0]["snapshots"].values():
        target = (ROOT / entry["local_path"]).resolve()
        sha = entry["commit"]
        if not target.is_relative_to(allowed) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Snapshot destination or commit is outside the evaluation manifest")
        if target.exists():
            snapshot(sha)  # Wrong/dirty existing worktrees fail; never overwrite or clean them.
        else:
            for command in (["git", "init", str(target)],
                    ["git", "-C", str(target), "remote", "add", "origin", "https://github.com/pallets/itsdangerous.git"],
                    ["git", "-C", str(target), "fetch", "--depth=1", "origin", sha],
                    ["git", "-C", str(target), "-c", "core.autocrlf=false", "checkout", "--detach", "FETCH_HEAD"]):
                subprocess.run(command, check=True, capture_output=True, timeout=90)
            snapshot(sha)
        if (target / "LICENSE.rst").read_bytes() != (DATA / "sources/LICENSE.itsdangerous.rst").read_bytes():
            raise ValueError("Snapshot license differs from the collected notice")
        print(sha, target, flush=True)


if __name__ == "__main__":
    main()
