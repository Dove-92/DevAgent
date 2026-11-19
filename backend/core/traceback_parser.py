"""Bounded Python traceback/log parser. Paths are strings, never file-read requests."""
import re
from pathlib import PurePosixPath, PureWindowsPath

from backend.core.logger import redact

FRAME = re.compile(r'File "([^"\r\n]{1,1024})", line ([0-9]{1,10})(?:, in ([^\r\n]{1,200}))?')
EXCEPTION = re.compile(r'^([\w.]{1,200})(?::\s*(.*))?$')
LOG_EXCEPTION = re.compile(r'\b([\w.]*(?:Error|Exception|Interrupt|Exit))(?::\s*(.*))?$')
LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "FATAL", "Traceback"}


def sanitize_text(value, limit=1000):
    value = redact(value)
    value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', value)
    value = re.sub(r'[A-Za-z]:[\\/][^\s\'"\]\),;]+', '[PATH]', value)
    value = re.sub(r'(?<![\w])/(?:[^\s\'"\]\),;]+)', '[PATH]', value)
    return ''.join(c for c in value if c in '\n\t' or ord(c) >= 32)[:limit]


def parse_traceback(value):
    frames, exceptions, limitations = [], [], []
    chain = 0
    pending = None
    for line in value.splitlines():
        if "ExceptionGroup:" in line or "Exception Group Traceback" in line:
            limitations.append("UNSUPPORTED_EXCEPTION_GROUP: full exception-group trees are not analyzed.")
        if "Traceback (most recent call last):" in line:
            chain += 1
            pending = None
            continue
        found = FRAME.search(line)
        if found:
            pending = None
            if len(frames) >= 50:
                limitations.append("FRAME_LIMIT: at most 50 frames retained.")
                continue
            path, number, function = found.groups()
            if int(number) < 1:
                continue
            function = sanitize_text(function or "<module>", 200)
            if not (function.isidentifier() or function in ("<module>", "<lambda>", "<listcomp>", "<genexpr>", "<dictcomp>", "<setcomp>")):
                function = "unknown"
            frames.append({"index": len(frames), "path": path, "line": int(number), "function": function,
                           "chain": chain, "code_line": None})
            pending = frames[-1]
            continue
        stripped = line.strip()
        if pending is not None and line.startswith("    ") and stripped and not set(stripped) <= set(" ^~|"):
            pending["code_line"] = stripped
            pending = None
            continue
        matched = EXCEPTION.fullmatch(stripped) if chain and not line.startswith(" ") else None
        if matched is None or matched[1] in LEVELS:
            matched = LOG_EXCEPTION.search(stripped)
        if matched and matched[1] not in LEVELS:
            kind = matched[1]
            if ":" not in stripped and not kind.endswith(("Error", "Exception", "Interrupt", "Exit")) and any(e["chain"] == chain for e in exceptions):
                continue  # Bare notes after a completed exception are not a new exception.
            is_type = ":" in stripped or kind.rsplit(".", 1)[-1][:1].isupper()
            if (chain and is_type) or kind.endswith(("Error", "Exception", "Interrupt", "Exit")):
                parsed = {"type": sanitize_text(kind, 200), "message": sanitize_text(matched[2] or ""), "chain": chain}
                if (exceptions and not parsed["message"] and exceptions[-1]["message"]
                        and parsed["chain"] == exceptions[-1]["chain"]
                        and parsed["type"] == exceptions[-1]["type"]):
                    continue  # Pytest excerpts can repeat the exception type after the detailed error line.
                exceptions.append(parsed)
    if len(exceptions) > 1:
        limitations.append("CHAINED_EXCEPTIONS: earlier stacks are context; the last exception is the analysis target.")
    if not exceptions:
        limitations.append("UNPARSED_EXCEPTION: no supported exception type was found.")
    return {"exception": {k: v for k, v in (exceptions[-1] if exceptions else {"type": "UnknownError", "message": "No supported exception could be parsed."}).items() if k != "chain"},
            "frames": frames, "exceptions": exceptions[-5:], "limitations": list(dict.fromkeys(limitations)),
            "supported": bool(exceptions) and not any(s.startswith(("UNSUPPORTED_EXCEPTION_GROUP", "FRAME_LIMIT")) for s in limitations)}


def resolve_frame_path(raw, root, files):
    """No stat/open/resolve on raw paths, including out-of-repository absolute paths."""
    path = raw.replace("\\", "/")
    if not path or path.startswith("<") or any(p in ("", ".", "..", "site-packages", "dist-packages") for p in path.lstrip("/").split("/")):
        return None
    windows = bool(re.match(r'^[A-Za-z]:/', path))
    if path.startswith("//"):
        return None
    if windows or path.startswith("/"):
        path_type = PureWindowsPath if windows else PurePosixPath
        try:
            relative = path_type(path).relative_to(path_type(str(root).replace("\\", "/"))).as_posix()
        except ValueError:
            return None
        matches = [f for f in files if f.casefold() == relative.casefold()] if windows else [f for f in files if f == relative]
    else:
        if ":" in path:
            return None
        matches = [f for f in files if f == path]
        if not matches:
            matches = [f for f in files if f.endswith("/" + path)]
    return matches[0] if len(matches) == 1 and matches[0].endswith(".py") else None
