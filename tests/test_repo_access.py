import os
import subprocess
from pathlib import Path

import pytest

from backend.core.repo_access import GitRepository, RepositoryError, allowed_file
from scripts.prepare_demo_repository import prepare_demo_repository


@pytest.fixture
def repository(tmp_path):
    base = tmp_path / "repos"
    return prepare_demo_repository(base), base


def test_fixed_commit_blob_read_and_dirty_detection(repository):
    root, base = repository
    git = GitRepository(root, [base])
    commit = git.clean_head()
    files = git.files(commit)
    assert set(files) == {"accounts.py", "retry_policy.py", "README.md"}
    assert "class AccountStore" in git.read_blob(files["accounts.py"])
    (root / "accounts.py").write_text("changed\n")
    with pytest.raises(RepositoryError) as error: git.ensure_unchanged(commit)
    assert error.value.code == "DIRTY_REPOSITORY"


def test_allowlist_and_git_config_filters_fail_before_execution(repository, tmp_path):
    root, base = repository
    with pytest.raises(RepositoryError) as error: GitRepository(root, [tmp_path / "another"])
    assert error.value.code == "PATH_DENIED"
    with (root / ".git/config").open("a", encoding="utf-8") as f:
        f.write('\n[filter "untrusted"]\n    clean = echo should-never-run\n')
    with pytest.raises(RepositoryError) as error: GitRepository(root, [base])
    assert error.value.code == "PATH_DENIED"


def test_git_write_network_and_config_mutation_are_not_capabilities(repository):
    root, base = repository
    git = GitRepository(root, [base])
    for args in (("fetch", "https://invalid.example/repository"), ("clean", "-fdx"),
                 ("config", "--local", "alias.bad", "!arbitrary")):
        with pytest.raises(RepositoryError) as error: git.git(*args)
        assert error.value.code == "GIT_OPERATION_DENIED"


@pytest.mark.parametrize("path", [".env", ".env.local", ".git/config.md", "data/private.py", "venv/x.py", "node_modules/a.md", "key.pem"])
def test_secret_generated_and_binary_paths_are_excluded(path):
    assert not allowed_file(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction check")
def test_real_windows_junction_is_rejected(repository, tmp_path):
    root, base = repository
    link = base / "junction"
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(root)], capture_output=True)
    if result.returncode:
        pytest.skip("Local junction creation is unavailable")
    try:
        with pytest.raises(RepositoryError) as error: GitRepository(link, [base])
        assert error.value.code == "PATH_DENIED"
    finally:
        os.rmdir(link)  # Remove only this junction; never recurse into its target.
