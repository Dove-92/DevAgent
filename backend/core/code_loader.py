"""Line-faithful Python AST/Markdown chunks; no imports or execution of source."""

import ast
import hashlib
import json
import re
from dataclasses import dataclass
from uuid import UUID

from backend.agents.contracts import SourceRef
from backend.core.repo_access import GitRepository, failure


@dataclass(frozen=True)
class CodeChunk:
    id: str
    content: str
    source: SourceRef

    def row(self):
        source = self.source.model_dump(mode="json")
        source.pop("kind")
        source["symbol"] = source["symbol"] or ""
        return {"id": self.id, "content": self.content, "source_name": self.source.file_path, **source}


def make_chunk(repo: UUID, commit: str, path: str, symbol: str, start: int, end: int, content: str) -> CodeChunk:
    if len(symbol.encode()) > 512:
        raise failure("INDEX_LIMIT", "A symbol exceeds the collection metadata limit.")
    digest = hashlib.sha256(content.encode()).hexdigest()
    source = SourceRef(repository=repo, commit=commit, file_path=path, symbol=symbol, start_line=start, end_line=end, content_hash=digest)
    raw = json.dumps(source.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return CodeChunk(hashlib.sha256(raw.encode()).hexdigest(), content, source)


def _byte_pieces(value: str, limit: int):
    while value:
        low, high = 1, len(value)
        while low < high:
            mid = (low + high + 1) // 2
            if len(value[:mid].encode()) <= limit: low = mid
            else: high = mid - 1
        yield value[:low]
        value = value[low:]


def split_line_windows(repo, commit, path, symbol, lines, start, end):
    index = start
    while index <= end:
        if len(lines[index - 1].encode()) > 7000:
            for piece in _byte_pieces(lines[index - 1], 7000):
                yield make_chunk(repo, commit, path, symbol, index, index, piece)
            index += 1
            continue
        stop = min(index + 79, end)
        while len("\n".join(lines[index - 1:stop]).encode()) > 7000:
            stop -= 1
        content = "\n".join(lines[index - 1:stop])
        if content.strip():
            yield make_chunk(repo, commit, path, symbol, index, stop, content)
        if stop == end:
            break
        index = max(index + 1, stop - 9)


def _start(node):
    return min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])


def parse_python(value: str):
    try:
        tree = ast.parse(value)
    except SyntaxError:
        return [(1, len(value.split("\n")), "<module>")], True
    ranges, cursor = [], 1
    def emit(start, end, symbol):
        if start <= end: ranges.append((start, end, symbol))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start, end = _start(node), node.end_lineno
        emit(cursor, start - 1, "<module>")
        if isinstance(node, ast.ClassDef):
            class_cursor = start
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    emit(class_cursor, _start(method) - 1, node.name)
                    emit(_start(method), method.end_lineno, f"{node.name}.{method.name}")
                    class_cursor = method.end_lineno + 1
            emit(class_cursor, end, node.name)
        else:
            emit(start, end, node.name)
        cursor = end + 1
    emit(cursor, len(value.split("\n")), "<module>")
    return ranges, False


def chunk_markdown(value: str):
    lines, headings, fence = value.split("\n"), [], None
    for index, line in enumerate(lines, 1):
        mark = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if mark:
            token = mark.group(1)
            if fence is None: fence = token
            elif token[0] == fence[0] and len(token) >= len(fence): fence = None
            continue
        if fence is None and re.match(r"^ {0,3}#{1,6}\s+", line):
            headings.append((index, line.lstrip().lstrip("#").strip()))
    ranges, cursor, symbol = [], 1, "<document>"
    for line, title in headings:
        if cursor < line: ranges.append((cursor, line - 1, symbol))
        cursor, symbol = line, title
    ranges.append((cursor, len(lines), symbol))
    return ranges


def chunk_source(repo, commit, path, value):
    lines = value.split("\n")
    ranges, fallback = parse_python(value) if path.lower().endswith(".py") else (chunk_markdown(value), False)
    chunks = [c for start, end, symbol in ranges for c in split_line_windows(repo, commit, path, symbol, lines, start, end)]
    return chunks, fallback


def load_repository(repo_id: UUID, git: GitRepository, commit: str):
    files = git.files(commit)
    chunks, fallbacks, total = [], [], 0
    for path, blob in files.items():
        value = git.read_blob(blob)
        total += len(value.encode())
        if total > 8 * 1024 * 1024:
            raise failure("INDEX_LIMIT", "Repository text exceeds the 8 MiB first-version limit.")
        parts, fallback = chunk_source(repo_id, commit, path, value)
        chunks.extend(parts)
        if fallback: fallbacks.append(path)
        if len(chunks) > 2000:
            raise failure("INDEX_LIMIT", "Repository exceeds 2000 source chunks.")
    if not chunks:
        raise failure("EMPTY_REPOSITORY", "No eligible source chunks were found.")
    chunks = list({c.id: c for c in chunks}.values())
    return chunks, {"files": len(files), "chunks": len(chunks), "ast_fallback_files": fallbacks}


def verify_chunk(chunk: CodeChunk, git: GitRepository, files: dict):
    source = chunk.source
    if source.file_path not in files:
        raise failure("INVALID_SOURCE", "Retrieved source is not an eligible committed file.")
    value = git.read_blob(files[source.file_path])
    lines = value.split("\n")
    if source.end_line > len(lines) or chunk.content not in "\n".join(lines[source.start_line - 1:source.end_line]):
        raise failure("INVALID_SOURCE", "Retrieved content does not match the committed source range.")
    expected = make_chunk(source.repository, source.commit, source.file_path, source.symbol or "", source.start_line, source.end_line, chunk.content)
    if expected.id != chunk.id or expected.source.content_hash != source.content_hash:
        raise failure("INVALID_SOURCE", "Retrieved chunk identity/hash is invalid.")
