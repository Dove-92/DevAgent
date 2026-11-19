"""Explicit build only. Runtime never pulls images or installs dependencies."""
import hashlib
import json
import argparse
from pathlib import Path
import subprocess

from backend.config import PROJECT_ROOT

DIRECTORY = PROJECT_ROOT / "docker/pytest"
TAG = "devagent-pytest:python311-basic-v1"
BUILD_FILES = ("Dockerfile", "requirements.txt", "pytest.ini", "entrypoint.py")


def build(rebuild=False):
    lock = DIRECTORY / "image.lock.json"
    if lock.exists() and not rebuild:
        from backend.core.test_runner import trusted_image
        print(json.dumps({"status": "already_built", "image_id": trusted_image()}))
        return
    existing = subprocess.run(["docker", "image", "inspect", TAG], capture_output=True)
    if existing.returncode == 0 and not lock.exists():
        raise SystemExit("Tag exists without this project's lock; refusing to replace/adopt it.")
    subprocess.run(["docker", "build", "--pull=false", "-t", TAG, str(DIRECTORY)], check=True)
    image = json.loads(subprocess.run(["docker", "image", "inspect", TAG], check=True, capture_output=True, text=True).stdout)[0]
    data = {"profile": "python311-basic", "image_id": image["Id"], "tag": TAG,
            "build_files": {n: hashlib.sha256((DIRECTORY / n).read_bytes()).hexdigest() for n in BUILD_FILES}}
    from backend.core.repo_access import _no_links
    _no_links(lock)
    with lock.open("w" if rebuild else "x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
    print(json.dumps({"status": "built", "image_id": image["Id"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true", help="Explicitly rebuild and update this project's image lock; never delete old images.")
    build(parser.parse_args().rebuild)
