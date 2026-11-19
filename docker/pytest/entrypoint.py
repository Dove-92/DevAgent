"""Trusted PID 1. Bounded pytest output and JUnit transport; no host RW mounts."""
import base64
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

COMMAND = [sys.executable, "-s", "-m", "pytest", "-c", "/runner/pytest.ini",
           "/generated/test_generated.py", "--rootdir=/workspace", "--noconftest",
           "-o", "cache_dir=/tmp/pytest-cache", "--junitxml=/results/junit.xml"]


def main():
    child = subprocess.Popen(COMMAND, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    output, exceeded = bytearray(), False
    while True:
        chunk = child.stdout.read1(65536)
        if not chunk:
            break
        room = 1024 * 1024 - len(output)
        output.extend(chunk[:max(room, 0)])
        if len(chunk) > room and not exceeded:
            exceeded = True
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    exit_code = child.wait()
    report = {"schema": 1, "exit_code": exit_code, "output_limit": exceeded,
              "log": output.decode("utf-8", errors="replace"), "junit": None}
    try:
        fd = os.open("/results/junit.xml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 5 * 1024 * 1024:
                raise ValueError()
            value = stream.read(5 * 1024 * 1024 + 1)
            if len(value) > 5 * 1024 * 1024:
                raise ValueError()
            report["junit"] = base64.b64encode(value).decode("ascii")
    except (OSError, ValueError):
        report["report_error"] = "MISSING_OR_INVALID_JUNIT"
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
