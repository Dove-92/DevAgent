"""Optional, one-hop same-file source context; never executes reviewed code."""

import ast
from pathlib import Path

from backend.core.code_loader import make_chunk
from backend.core.repo_access import GitRepository, source_repository, RepositoryCatalog, failure

MAX_SOURCE_FILES = 4
MAX_CALLEES = 4
MAX_SOURCE_ITEMS = 8
MAX_SOURCE_BYTES = 12 * 1024
MAX_CALLEE_LINES = 80


def direct_callee_ranges(content: str, changed_lines: set[int], *, callee_limit=MAX_CALLEES):
    """Resolve only unambiguous module functions and same-class self/cls calls."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return [], ['SOURCE_CONTEXT_SYNTAX: source context was not inferred.']
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    functions = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.setdefault((None, node.name), []).append(node)
        elif isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions.setdefault((node, method.name), []).append(method)
    selected, unresolved = [], False
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not any(call.lineno <= n <= call.end_lineno for n in changed_lines):
            continue
        owner = parents.get(call)
        while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            owner = parents.get(owner)
        cls = parents.get(owner)
        cls = cls if isinstance(cls, ast.ClassDef) else None
        candidates = []
        if isinstance(call.func, ast.Name):
            # Local parameters/assignments can shadow a module function.
            bound = ({n.id for n in ast.walk(owner) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                     | {n.arg for n in ast.walk(owner) if isinstance(n, ast.arg)}) if owner is not None else set()
            if call.func.id not in bound:
                candidates = functions.get((None, call.func.id), [])
        elif (cls is not None and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
              and call.func.value.id in ('self', 'cls') and isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef))
              and owner.args.args and owner.args.args[0].arg == call.func.value.id
              and not any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == call.func.value.id
                          for n in ast.walk(owner))):
            candidates = functions.get((cls, call.func.attr), [])
        if len(candidates) == 1 and candidates[0] is not owner and candidates[0] not in selected:
            selected.append(candidates[0])
        elif len(candidates) != 1 or candidates[0] is owner:
            unresolved = True
    ranges, warnings, included = [], [], []
    if unresolved:
        warnings.append('SOURCE_CONTEXT_UNRESOLVED: some changed-line calls could not be resolved within the same file; no implementation was inferred.')
    for node in sorted(selected, key=lambda n: n.lineno):
        if len(included) >= callee_limit:
            warnings.append('SOURCE_CONTEXT_LIMIT: extra direct callees were omitted.')
            continue
        if node.end_lineno - node.lineno + 1 > MAX_CALLEE_LINES:
            warnings.append('SOURCE_CONTEXT_LIMIT: a long callee was omitted, not truncated.')
            continue
        cls = parents.get(node)
        symbol = f'{cls.name}.{node.name}' if isinstance(cls, ast.ClassDef) else node.name
        ranges.append((node.lineno, node.end_lineno, symbol))
        included.append(node)
    # Bind globals used by the selected bodies without unrelated imports.
    used = {n.id for node in included for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {alias.asname or alias.name.split('.')[0] for alias in node.names}
            if names & used:
                ranges.append((node.lineno, node.end_lineno, '<imports>'))
    return ranges, warnings


def prepare_source_context(request, context, settings):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.read_locked(request.repo_id, context.user_id) as session:
            git = source_repository(session.record,settings,request.context_commit,legacy_git=GitRepository)
            git.ensure_unchanged(request.context_commit)
            files = git.files(request.context_commit)
            from backend.core.diff_parser import parse_unified_diff
            parsed = parse_unified_diff(request.patch)
            chunks, warnings, size, callees = [], [], 0, 0
            eligible = [f for f in parsed.files if not f.skipped_reason and f.new_path and f.new_path.endswith('.py')]
            if len(eligible) > MAX_SOURCE_FILES:
                warnings.append('SOURCE_CONTEXT_LIMIT: only the first four changed Python files were considered.')
            for file in eligible[:MAX_SOURCE_FILES]:
                if file.new_path not in files:
                    raise failure('DIFF_COMMIT_MISMATCH', 'Changed source is absent from the selected commit.')
                value = git.read_blob(files[file.new_path])
                lines = value.split('\n')
                changed = set()
                for hunk in file.hunks:
                    for row in hunk.lines:
                        if row.new_line is None:
                            continue
                        if row.new_line > len(lines) or lines[row.new_line - 1] != row.text:
                            raise failure('DIFF_COMMIT_MISMATCH', 'Diff new-side lines differ from the fixed commit.')
                        if row.kind == 'add':
                            changed.add(row.new_line)
                ranges, notes = direct_callee_ranges(value, changed, callee_limit=MAX_CALLEES - callees)
                warnings.extend(notes)
                file_callees = 0
                for start, end, symbol in ranges:
                    if symbol == '<imports>' and not file_callees:
                        continue
                    text = '\n'.join(lines[start - 1:end])
                    if len(chunks) >= MAX_SOURCE_ITEMS or size + len(text.encode()) > MAX_SOURCE_BYTES:
                        warnings.append('SOURCE_CONTEXT_LIMIT: extra complete source blocks were omitted.')
                        continue
                    chunks.append(make_chunk(request.repo_id, request.context_commit, file.new_path, symbol, start, end, text))
                    size += len(text.encode())
                    callees += symbol != '<imports>'
                    file_callees += symbol != '<imports>'
            git.ensure_unchanged(request.context_commit)
            return chunks, list(dict.fromkeys(warnings))
    finally:
        catalog.close()
