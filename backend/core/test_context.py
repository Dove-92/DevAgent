"""Fixed-commit test context/artifacts; never import repository Python on the host."""

import ast
import hashlib
import json
from pathlib import Path, PureWindowsPath
from uuid import UUID

from backend.config import PROJECT_ROOT, get_settings
from backend.core.repo_access import GitRepository, RepositoryCatalog, _no_links, failure

ARTIFACT_ROOT = PROJECT_ROOT / "data/artifacts"
MAX_TEST_BYTES = 64 * 1024


def get_catalog():
    return RepositoryCatalog(get_settings())


def portable_snapshot_path(name):
    # Windows device names remain special even under an otherwise allowed root.
    if any(PureWindowsPath(part).is_reserved() or part != part.rstrip(" .") or any(c in part for c in '<>"|?*')
           for part in name.split("/")):
        raise failure("PATH_DENIED", "Snapshot filenames must be portable ordinary file paths.")
    return name


def parse_target(path, source, symbol=None):
    portable_snapshot_path(path)
    if not path.endswith(".py") or len(source.encode()) > 48 * 1024:
        raise failure("TARGET_UNSUPPORTED", "Select a Python source file up to 48 KiB.")
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    if not parts or not all(p.isidentifier() for p in parts):
        raise failure("TARGET_UNSUPPORTED", "Target must have an importable Python module path.")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        raise failure("TARGET_SYNTAX", "Target source cannot be parsed as Python.") from None
    symbols = []
    def visit(body, prefix=""):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                symbols.append({"name": name, "kind": type(node).__name__, "start_line": min(
                    [node.lineno] + [d.lineno for d in node.decorator_list]), "end_line": node.end_lineno,
                    "signature": ast.unparse(node.args) if hasattr(node, "args") else ""})
                if isinstance(node, ast.ClassDef):
                    visit(node.body, name + ".")
    visit(tree.body)
    if symbol is not None and not any(s["name"] == symbol for s in symbols):
        raise failure("SYMBOL_NOT_FOUND", "Requested function/class is not present in the target file.")
    return {"path": path, "module": ".".join(parts), "symbol": symbol,
            "source": source, "symbols": symbols, "content_hash": hashlib.sha256(source.encode()).hexdigest()}


def load_target(request, context):
    catalog = get_catalog()
    try:
        with catalog.locked(request.repo_id, context.user_id) as session:
            git = GitRepository(Path(session.record.root_path), catalog.settings.repo_allowed_roots)
            git.clean_head()
            files = git.files(request.commit)
            if request.path not in files:
                raise failure("TARGET_NOT_FOUND", "Target is not an allowed ordinary committed source file.")
            source = git.read_blob(files[request.path])
            return {**parse_target(request.path, source, request.symbol), "commit": request.commit}
    finally:
        catalog.close()


def validate_tests(code, module):
    if not isinstance(code, str) or not code.strip() or len(code.encode()) > MAX_TEST_BYTES:
        return "TEST_SIZE: generated code must be nonempty and at most 64 KiB."
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return "TEST_SYNTAX: generated code is not valid Python."
    imported = any(isinstance(n, ast.Import) and any(a.name == module for a in n.names)
                   or isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == module for n in ast.walk(tree))
    tests = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]
    if not imported or not tests or not any(isinstance(n, ast.Assert) for t in tests for n in ast.walk(t)):
        return "TEST_STRUCTURE: require target module import, a test_ function and an assertion."
    return None  # Static checks are not an execution sandbox or proof of test quality.


def artifact_directory(report_id):
    path = ARTIFACT_ROOT / str(UUID(str(report_id)))
    _no_links(path)
    return path


def save_artifact(request, context, target, code):
    """Export only permitted blobs; fail on collisions rather than reuse an old run."""
    catalog = get_catalog()
    try:
        with catalog.locked(request.repo_id, context.user_id) as session:
            git = GitRepository(Path(session.record.root_path), catalog.settings.repo_allowed_roots)
            git.clean_head()
            blobs = git.files(request.commit)
            if request.path not in blobs or hashlib.sha256(git.read_blob(blobs[request.path]).encode()).hexdigest() != target["content_hash"]:
                raise failure("TARGET_CHANGED", "Target snapshot no longer matches the generated test context.")
            contents, size = {}, 0
            for name, blob in blobs.items():
                portable_snapshot_path(name)
                value = git.read_blob(blob)
                size += len(value.encode())
                if size > 8 * 1024 * 1024:
                    raise failure("SNAPSHOT_LIMIT", "Python basic snapshot exceeds 8 MiB.")
                contents[name] = value
            path = artifact_directory(context.request_id)
            path.mkdir(parents=True, exist_ok=False)
            (path / "workspace").mkdir()
            (path / "generated").mkdir()
            hashes = {}
            for name, value in contents.items():
                dest = path / "workspace" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(value, encoding="utf-8", newline="\n")
                hashes[name] = hashlib.sha256(value.encode()).hexdigest()
            test = path / "generated/test_generated.py"
            test.write_text(code, encoding="utf-8", newline="\n")
            artifact = {"report_id": str(context.request_id), "name": "test_generated.py",
                        "content_hash": hashlib.sha256(code.encode()).hexdigest()}
            manifest = {"user_id": str(context.user_id), "repository": str(request.repo_id),
                        "commit": request.commit, "profile": request.profile, "files": hashes,
                        "artifact": artifact}
            (path / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            return artifact
    finally:
        catalog.close()


def verified_artifact(report_id, context, profile):
    path = artifact_directory(report_id)
    if UUID(str(report_id)) != context.request_id or profile != "python311-basic":
        raise failure("EXECUTION_DENIED", "Execution requires the current trusted report and fixed profile.")
    manifest_path = path / "manifest.json"
    _no_links(manifest_path)
    if manifest_path.stat().st_size > 128 * 1024:
        raise failure("ARTIFACT_INVALID", "Manifest exceeds its limit.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["user_id"] != str(context.user_id) or manifest["profile"] != profile or manifest["artifact"]["report_id"] != str(report_id):
        raise failure("EXECUTION_DENIED", "Artifact does not belong to the current user/report/profile.")
    expected = {"workspace/"+name: digest for name, digest in manifest["files"].items()}
    expected["generated/test_generated.py"] = manifest["artifact"]["content_hash"]
    actual = {}
    total = 0
    for directory in ("workspace", "generated"):
        _no_links(path / directory)
        for item in (path / directory).rglob("*"):
            _no_links(item)
            if item.is_file():
                total += item.stat().st_size
                if total > 8 * 1024 * 1024 + MAX_TEST_BYTES:
                    raise failure("ARTIFACT_INVALID", "Artifact exceeds its size limit.")
                actual[item.relative_to(path).as_posix()] = hashlib.sha256(item.read_bytes()).hexdigest()
    if actual != expected:
        raise failure("ARTIFACT_INVALID", "Snapshot/test files differ from their manifest.")
    return path, manifest
