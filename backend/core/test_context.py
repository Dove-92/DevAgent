"""Fixed-commit test context/artifacts; never import repository Python on the host."""

import ast
import hashlib
import json
from pathlib import Path, PureWindowsPath
from uuid import UUID

from backend.config import PROJECT_ROOT, get_settings
from backend.core.repo_access import GitRepository, source_repository, RepositoryCatalog, _no_links, failure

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
        with catalog.read_locked(request.repo_id, context.user_id) as session:
            git = source_repository(session.record,catalog.settings,request.commit,legacy_git=GitRepository)
            git.clean_head()
            files = git.files(request.commit)
            if request.path not in files:
                raise failure("TARGET_NOT_FOUND", "Target is not an allowed ordinary committed source file.")
            source = git.read_blob(files[request.path])
            return {**parse_target(request.path, source, request.symbol), "commit": request.commit}
    finally:
        catalog.close()


def validate_tests(code, module, symbol=None):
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
    pytest_names = {"pytest"}
    raises_names = set()
    target_names, module_names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pytest":
                    pytest_names.add(alias.asname or alias.name)
                if alias.name == module:
                    module_names.add(alias.asname or module.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module == "pytest":
                raises_names.update(a.asname or a.name for a in node.names if a.name == "raises")
            if node.module == module:
                target_names.update(a.asname or a.name for a in node.names
                                    if symbol is None or a.name == symbol.split('.')[0])
    def pytest_call(node, name):
        return (isinstance(node, ast.Call) and
                (isinstance(node.func, ast.Attribute) and node.func.attr == name
                 and isinstance(node.func.value, ast.Name) and node.func.value.id in pytest_names
                 or name == "raises" and isinstance(node.func, ast.Name) and node.func.id in raises_names))
    def target_call(node):
        if not isinstance(node, ast.Call):
            return False
        if symbol and isinstance(node.func, ast.Attribute) and node.func.attr != symbol.split('.')[-1]:
            return False
        func = node.func
        while isinstance(func, ast.Attribute):
            func = func.value
        return isinstance(func, ast.Name) and func.id in target_names | module_names
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and (node.type is None or
                any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException") for n in ast.walk(node.type))):
            return "TEST_EXCEPTION_TOO_BROAD: do not suppress unspecified exceptions."
        if pytest_call(node, "skip") or pytest_call(node, "xfail"):
            return "TEST_UNVERIFIED: skipped/expected-failure tests cannot verify behavior."
        if pytest_call(node, "raises"):
            exception = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "expected_exception"), None)
            if (exception is None or isinstance(exception, (ast.Tuple, ast.List))
                    or any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException")
                           or isinstance(n, ast.Attribute) and n.attr in ("Exception", "BaseException")
                           for n in ast.walk(exception))):
                return "TEST_EXCEPTION_TOO_BROAD: use one specific exception per input scenario."
    for test in tests:
        nodes = list(ast.walk(test))
        assertions = [n for n in nodes if isinstance(n, ast.Assert)]
        # Follow local result variables; an unrelated assertion is not a target assertion.
        observed = set()
        assignments = [n for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign))]
        for _ in range(len(assignments) + 1):
            before = len(observed)
            for assignment in assignments:
                if assignment.value is not None and any(target_call(n) or isinstance(n, ast.Name) and n.id in observed
                                                       for n in ast.walk(assignment.value)):
                    targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
                    observed.update(n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))
            if len(observed) == before:
                break
        useful = any(any(target_call(n) or isinstance(n, ast.Name) and n.id in observed for n in ast.walk(a.test))
                     for a in assertions)
        raises = any(isinstance(n, (ast.With, ast.AsyncWith))
                     and any(pytest_call(item.context_expr, "raises") for item in n.items)
                     and any(target_call(child) for statement in n.body for child in ast.walk(statement)) for n in nodes)
        if not any(target_call(n) for n in nodes) or not (useful or raises):
            return "TEST_ASSERTION: each test must call the target and assert observable behavior."
        for decorator in test.decorator_list:
            text = ast.unparse(decorator)
            if any(text.startswith(name + ".mark." + mark) for name in pytest_names for mark in ("skip", "xfail")):
                return "TEST_UNVERIFIED: skip/xfail decorators cannot verify behavior."
    return None  # Static checks are not an execution sandbox or proof of test quality.


def artifact_directory(report_id):
    path = ARTIFACT_ROOT / str(UUID(str(report_id)))
    _no_links(path)
    return path


def save_artifact(request, context, target, code):
    """Export only permitted blobs; fail on collisions rather than reuse an old run."""
    catalog = get_catalog()
    try:
        with catalog.read_locked(request.repo_id, context.user_id) as session:
            git = source_repository(session.record,catalog.settings,request.commit,legacy_git=GitRepository)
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
    binding = context.repository_snapshot
    if binding and (manifest['repository'] != str(binding.repository_id) or manifest['commit'] != binding.commit):
        raise failure('EXECUTION_DENIED', 'Artifact version differs from the fixed workcopy task.')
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
