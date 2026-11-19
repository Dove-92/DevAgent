from pathlib import Path
import subprocess

import pytest

from backend.core.diff_parser import build_line_map, parse_unified_diff
from backend.core.exceptions import FileParseError, InvalidInputError

PATCH = Path(__file__).resolve().parents[1].joinpath("examples/diffs/sql_injection.diff").read_text(encoding="utf-8")


def diff(old="a.py", new="a.py", body="@@ -1 +1 @@\n-old\n+new\n", metadata=""):
    return f"diff --git a/{old} b/{new}\n{metadata}--- a/{old}\n+++ b/{new}\n{body}"


def test_maps_both_sides_without_reading_worktree():
    parsed = parse_unified_diff(PATCH)
    mapping = build_line_map(parsed)
    assert parsed.changed_lines == 2 and len(parsed.files) == 1
    assert mapping[("app/users.py", "LEFT", 2)].kind == "remove"
    assert mapping[("app/users.py", "RIGHT", 2)].kind == "add"
    assert mapping[("app/users.py", "RIGHT", 4)].kind == "context"
    assert parsed.patch_hash != parse_unified_diff(PATCH.replace("\n", "\r\n")).patch_hash


def test_add_delete_and_no_newline_marker():
    added = "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+value = 1\n\\ No newline at end of file\n"
    deleted = "diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
    parsed = parse_unified_diff(added + deleted)
    assert parsed.files[0].old_path is None and parsed.files[1].new_path is None
    mapping = build_line_map(parsed)
    assert set(mapping) == {("new.py", "RIGHT", 1), ("old.py", "LEFT", 1)}


def test_rename_keeps_left_and_right_names():
    parsed = parse_unified_diff(diff("old.py", "new.py", metadata="similarity index 50%\nrename from old.py\nrename to new.py\n"))
    assert set(build_line_map(parsed)) == {("old.py", "LEFT", 1), ("new.py", "RIGHT", 1)}


@pytest.mark.parametrize("name", ["space name.py", "中文.py"])
def test_unquoted_spaces_and_unicode_paths(name):
    assert parse_unified_diff(diff(name, name)).files[0].path == name


def test_git_c_quoted_utf8_paths():
    path = r'"a/\344\270\255.py"'
    new_path = r'"b/\344\270\255.py"'
    patch = f"diff --git {path} {new_path}\n--- {path}\n+++ {new_path}\n@@ -1 +1 @@\n-old\n+new\n"
    assert parse_unified_diff(patch).files[0].path == "中.py"


@pytest.mark.parametrize("patch,reason", [
    ("diff --git a/image.png b/image.png\nBinary files a/image.png and b/image.png differ\n", "binary"),
    ("diff --git a/a.py b/b.py\nsimilarity index 100%\nrename from a.py\nrename to b.py\n", "metadata_only"),
    (diff(".env", ".env"), "sensitive_path"),
    (diff(metadata="old mode 100644\nnew mode 120000\n"), "symlink_or_submodule"),
])
def test_unsupported_or_sensitive_files_are_explicitly_skipped(patch, reason):
    parsed = parse_unified_diff(patch)
    assert parsed.files[0].skipped_reason == reason
    assert not build_line_map(parsed)


@pytest.mark.parametrize("patch", [
    "not a diff", "--- a/a.py\n+++ b/a.py\n", "diff --cc a.py\n", diff("../escape.py", "../escape.py"),
    diff(body="@@ -1,2 +1 @@\n-old\n+new\n"),
    diff(body="@@ -0 +1 @@\n-old\n+new\n"),
    diff(body="@@ -1 +1 @@\n-old\n+new\n+extra\n"),
    diff() + diff(),
    diff().replace("+++ b/a.py", "+++ b/other.py"),
    diff().replace("--- a/a.py", "--- /dev/null"),
    diff(body="@@ -1 +1 @@\n-old\n+new\n@@ -1 +2 @@\n-old\n+another\n"),
])
def test_malformed_ambiguous_or_overlapping_diffs_fail_closed(patch):
    with pytest.raises(FileParseError):
        parse_unified_diff(patch)


def test_limits_reject_instead_of_silently_truncating():
    for patch in ("界" * 90000, "".join(diff(f"a{i}.py", f"a{i}.py") for i in range(21)),
                  diff(body="@@ -0,0 +1,4001 @@\n" + "+new\n" * 4001)):
        with pytest.raises(InvalidInputError):
            parse_unified_diff(patch)


def test_roundtrip_real_local_git_diff(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.quotePath=true", *args],
                              cwd=tmp_path, check=True, capture_output=True).stdout
    git("init", "-q")
    for name in ("edit.py", "deleted.py", "space name.py", "中文.py", "old.py"):
        (tmp_path / name).write_bytes(("\n".join(f"value_{i} = {i}" for i in range(20)) + f"\n# {name}\n").encode("utf-8"))
    (tmp_path / "image.bin").write_bytes(b"\x00old")
    git("add", "--all")
    (tmp_path / "deleted.py").unlink()
    (tmp_path / "old.py").rename(tmp_path / "renamed.py")
    for name in ("edit.py", "space name.py", "中文.py"):
        path = tmp_path / name
        path.write_bytes(path.read_bytes().replace(b"value_5 = 5", b"value_5 = 500"))
    (tmp_path / "new.py").write_bytes(b"value = 1\n")
    (tmp_path / "image.bin").write_bytes(b"\x00new")
    git("add", "--intent-to-add", "new.py", "renamed.py")
    patch = git("diff", "--no-ext-diff", "--no-textconv", "--binary", "--find-renames", "--unified=2").decode("utf-8")
    parsed = parse_unified_diff(patch)
    assert len(parsed.files) == 7
    assert any(f.path == "中文.py" for f in parsed.files)
    assert any(f.old_path == "old.py" and f.new_path == "renamed.py" for f in parsed.files)
    assert any(f.skipped_reason == "binary" for f in parsed.files)
    assert build_line_map(parsed)[("edit.py", "RIGHT", 6)].text == "value_5 = 500"
