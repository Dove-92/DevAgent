"""Supervise acceptance timeout/cancellation; observe runtime RAM without killing for it."""
import json
from pathlib import Path
import subprocess
import time

import psutil


def run_guarded(command, output: Path, *, timeout=360,
                cancel=None, cwd=None):
    if output.exists():
        raise ValueError("Evidence exists; choose a new output filename.")
    before = psutil.virtual_memory().available / 2**20
    record = {"available_before_mib": round(before, 2), "runtime_ram_policy": "observe_only",
              "minimum_available_mib": round(before, 2),
              "peak_child_rss_mib": 0, "status": "running"}
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    child = None
    try:
        if cancel is not None and cancel.is_set():
            record["status"] = "cancelled"
            return record
        with output.with_suffix(".log").open("xb") as log:
            options = {"cwd": cwd} if cwd is not None else {}
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **options)
            record["child_pid"] = child.pid
            while child.poll() is None:
                available = psutil.virtual_memory().available / 2**20
                record["minimum_available_mib"] = round(min(record["minimum_available_mib"], available), 2)
                try:
                    rss = psutil.Process(child.pid).memory_info().rss / 2**20
                    record["peak_child_rss_mib"] = round(max(record["peak_child_rss_mib"], rss), 2)
                except psutil.NoSuchProcess:
                    break
                if cancel is not None and cancel.is_set():
                    record["status"] = "cancelled"
                    child.kill()
                    break
                if time.perf_counter() - started > timeout:
                    record["status"] = "stopped_timeout"
                    child.kill()
                    break
                time.sleep(.05)
            child.wait(timeout=15)
            record["returncode"] = child.returncode
            if record["status"] == "running":
                record["status"] = "passed" if child.returncode == 0 else "failed"
    except BaseException as exc:
        record.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=15)
        record["seconds"] = round(time.perf_counter() - started, 3)
        record["available_after_mib"] = round(psutil.virtual_memory().available / 2**20, 2)
        output.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record
