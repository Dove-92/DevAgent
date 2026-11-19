"""Bounded Git unified-diff parsing. Never reads a repository or executes Git."""

import ast
import hashlib
import re

from pydantic import ConfigDict, TypeAdapter, ValidationError

from backend.agents.contracts import ContractModel, RelativePath
from backend.core.exceptions import FileParseError, InvalidInputError

MAX_PATCH_BYTES = 256 * 1024
MAX_FILES = 20
MAX_CHANGED_LINES = 4000
_PATH = TypeAdapter(RelativePath)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?:.*)$")
_QUOTED = re.compile(r'^"(?:[^"\\]|\\.)*"')


class DiffLine(ContractModel):
    old_line: int | None
    new_line: int | None
    kind: str
    text: str


class DiffHunk(ContractModel):
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[DiffLine, ...]


class FileDiff(ContractModel):
    old_path: str | None
    new_path: str | None
    hunks: tuple[DiffHunk, ...]
    skipped_reason: str | None = None

    @property
    def path(self) -> str:
        return self.new_path or self.old_path


class ParsedDiff(ContractModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    patch_hash: str
    files: tuple[FileDiff, ...]
    changed_lines: int


def _decode_path(value: str) -> str:
    if value.startswith('"'):
        try:
            decoded = ast.literal_eval(value)
            if not isinstance(decoded, str):
                raise ValueError()
            if re.search(r"\\[0-7]{3}", value):
                decoded = decoded.encode("latin-1").decode("utf-8")
            return decoded
        except (ValueError, SyntaxError, UnicodeError):
            raise FileParseError("Invalid Git quoted path.") from None
    return value


def _path(value: str, prefix: str = "") -> str | None:
    value = _decode_path(value)
    if value == "/dev/null":
        return None
    if prefix and value.startswith(prefix):
        value = value[len(prefix):]
    try:
        return _PATH.validate_python(value)
    except ValidationError:
        raise FileParseError("Diff contains an unsafe or ambiguous path.") from None


def _header_paths(header: str) -> tuple[str | None, str | None]:
    value = header.removeprefix("diff --git ")
    if value.startswith('"'):
        match = _QUOTED.match(value)
        if not match or not value[match.end():].startswith(" "):
            raise FileParseError("Invalid diff file header.")
        left, right = match.group(), value[match.end() + 1:]
    elif ' "b/' in value:
        left, right = value.rsplit(' "b/', 1)
        right = '"b/' + right
    elif " b/" in value:
        left, right = value.split(" b/", 1)
        right = "b/" + right
    else:
        raise FileParseError("Expected a Git diff header with a/ and b/ paths.")
    return _path(left, "a/"), _path(right, "b/")


def _sensitive_path(path: str) -> bool:
    parts = path.lower().split("/")
    return any(p == ".git" or p in ("id_rsa", "id_ed25519")
               or p == ".env" or p.startswith(".env.") and p != ".env.example"
               or p.endswith((".pem", ".key")) for p in parts)


def _parse_hunk(lines: list[str], index: int) -> tuple[DiffHunk, int]:
    match = _HUNK.fullmatch(lines[index])
    if match is None:
        raise FileParseError("Invalid unified-diff hunk header.")
    old, old_count, new, new_count = match.groups()
    old, new = int(old), int(new)
    old_count, new_count = int(old_count) if old_count is not None else 1, int(new_count) if new_count is not None else 1
    if old_count and old == 0 or new_count and new == 0:
        raise FileParseError("Nonempty hunk ranges must start at line 1 or later.")
    old_used = new_used = 0
    rows = []
    index += 1
    while old_used < old_count or new_used < new_count:
        if index >= len(lines) or not lines[index] or lines[index][0] not in " +-":
            raise FileParseError("Hunk line counts do not match its header.")
        value = lines[index]
        kind = value[0]
        rows.append(DiffLine(old_line=old + old_used if kind != "+" else None,
                             new_line=new + new_used if kind != "-" else None,
                             kind={" ": "context", "+": "add", "-": "remove"}[kind], text=value[1:]))
        old_used += kind != "+"
        new_used += kind != "-"
        if old_used > old_count or new_used > new_count:
            raise FileParseError("Hunk contains more lines than declared.")
        index += 1
        if index < len(lines) and lines[index] == "\\ No newline at end of file":
            index += 1
    if not rows:
        raise FileParseError("Empty hunks are not supported.")
    return DiffHunk(old_start=old, old_count=old_count, new_start=new,
                    new_count=new_count, lines=tuple(rows)), index


def parse_unified_diff(patch: str) -> ParsedDiff:
    if len(patch.encode("utf-8")) > MAX_PATCH_BYTES:
        raise InvalidInputError("Diff exceeds 256 KiB.")
    if "\x00" in patch:
        raise FileParseError("Diff text contains NUL.")
    lines = [line.removesuffix("\r") for line in patch.split("\n")]
    files = []
    index = changed = 0
    while index < len(lines):
        if lines[index] == "":
            index += 1
            continue
        if not lines[index].startswith("diff --git "):
            raise FileParseError("Expected Git unified diff; preambles and combined diffs are unsupported.")
        if len(files) >= MAX_FILES:
            raise InvalidInputError("Diff exceeds 20 files; no files were silently truncated.")
        old_path, new_path = _header_paths(lines[index])
        index += 1
        hunks, skipped, markers = [], None, False
        while index < len(lines) and not lines[index].startswith("diff --git "):
            line = lines[index]
            if line.startswith("--- "):
                if markers or index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
                    raise FileParseError("Invalid old/new file markers.")
                marked_old = _path(line[4:].split("\t", 1)[0], "a/")
                marked_new = _path(lines[index + 1][4:].split("\t", 1)[0], "b/")
                if (marked_old is not None and marked_old != old_path
                        or marked_new is not None and marked_new != new_path):
                    raise FileParseError("File markers disagree with diff header paths.")
                old_path, new_path, markers = marked_old, marked_new, True
                index += 2
                continue
            if line.startswith("@@"):
                if not markers:
                    raise FileParseError("A text hunk requires old/new file markers.")
                hunk, index = _parse_hunk(lines, index)
                hunks.append(hunk)
                changed += sum(row.kind != "context" for row in hunk.lines)
                if changed > MAX_CHANGED_LINES:
                    raise InvalidInputError("Diff exceeds 4000 changed lines.")
                continue
            if line == "GIT binary patch" or line.startswith("Binary files "):
                skipped = "binary"
                index += 1
                while index < len(lines) and not lines[index].startswith("diff --git "):
                    index += 1
                break
            if line.startswith(("old mode 120000", "new mode 120000", "new file mode 120000", "deleted file mode 120000",
                                "old mode 160000", "new mode 160000", "new file mode 160000", "deleted file mode 160000")):
                skipped = "symlink_or_submodule"
            elif line.startswith("rename from "):
                if _path(line[12:]) != old_path:
                    raise FileParseError("Rename source disagrees with the file header.")
            elif line.startswith("rename to "):
                if _path(line[10:]) != new_path:
                    raise FileParseError("Rename target disagrees with the file header.")
            elif line and not line.startswith(("index ", "old mode ", "new mode ", "new file mode ", "deleted file mode ",
                                                "similarity index ", "dissimilarity index ", "copy from ", "copy to ")):
                raise FileParseError("Unexpected content outside a diff hunk.")
            index += 1
        if old_path is None and new_path is None:
            raise FileParseError("Diff must name at least one file.")
        if any((old_path is None and h.old_count != 0) or (new_path is None and h.new_count != 0) for h in hunks):
            raise FileParseError("Added/deleted file ranges disagree with /dev/null markers.")
        if any(_sensitive_path(p) for p in (old_path, new_path) if p is not None):
            skipped = "sensitive_path"
        if not hunks and skipped is None:
            skipped = "metadata_only"
        elif hunks and not any(row.kind != "context" for h in hunks for row in h.lines) and skipped is None:
            skipped = "no_changed_lines"
        files.append(FileDiff(old_path=old_path, new_path=new_path, hunks=tuple(hunks), skipped_reason=skipped))
    if not files:
        raise FileParseError("No Git file changes were found.")
    parsed = ParsedDiff(patch_hash=hashlib.sha256(patch.encode("utf-8")).hexdigest(), files=tuple(files), changed_lines=changed)
    build_line_map(parsed)  # Reject duplicate/overlapping coordinates before any model call.
    return parsed


def build_line_map(parsed: ParsedDiff) -> dict[tuple[str, str, int], DiffLine]:
    mapping = {}
    for file in parsed.files:
        if file.skipped_reason:
            continue
        for hunk in file.hunks:
            for row in hunk.lines:
                for path, side, number in ((file.old_path, "LEFT", row.old_line), (file.new_path, "RIGHT", row.new_line)):
                    if number is None or path is None:
                        continue
                    key = (path, side, number)
                    if key in mapping:
                        raise FileParseError("Diff contains duplicate or overlapping line coordinates.")
                    mapping[key] = row
    return mapping
