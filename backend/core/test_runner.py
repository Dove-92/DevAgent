"""Fixed Docker pytest profile. No generated Python executes in this process."""
import base64
import hashlib
import json
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from uuid import UUID

from backend.agents.test_gen.state import ExecutionResult, JUnitCounts
from backend.config import PROJECT_ROOT
from backend.core.logger import redact
from backend.core.repo_access import _no_links, failure
from backend.core.test_context import get_catalog, verified_artifact

PROFILE_DIR = PROJECT_ROOT / "docker/pytest"
SECCOMP = PROJECT_ROOT / "security/seccomp-pytest.json"
SECCOMP_SHA = "9dfb62aaa8323597bd591c78714fb0bddb19a28a01c8f170f5d55eb050c321ca"
TIMEOUT_SECONDS = 60
PROTOCOL_LIMIT = 16 * 1024 * 1024  # Bounded base64 JUnit + JSON-escaped 1 MiB child log.


def docker(*args):
    try:
        result = subprocess.run(["docker", *args], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise failure("DOCKER_UNAVAILABLE", "Docker command unavailable or timed out.") from None
    if result.returncode or len(result.stdout) > 2 * 1024 * 1024:
        raise failure("DOCKER_UNAVAILABLE", "Docker command failed or exceeded its control-output limit.")
    return result.stdout


def trusted_image():
    _no_links(SECCOMP)
    if not SECCOMP.is_file() or hashlib.sha256(SECCOMP.read_bytes()).hexdigest() != SECCOMP_SHA:
        raise failure("RUNNER_PROFILE", "Pinned seccomp policy is missing or changed.")
    lock = PROFILE_DIR / "image.lock.json"
    _no_links(lock)
    if not lock.is_file() or lock.stat().st_size > 8192:
        raise failure("RUNNER_IMAGE", "Build the fixed pytest image explicitly before execution.")
    data = json.loads(lock.read_text(encoding="utf-8"))
    image = data.get("image_id", "")
    if data.get("profile") != "python311-basic" or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise failure("RUNNER_IMAGE", "Invalid pinned image identity.")
    if set(data.get("build_files", {})) != {"Dockerfile", "requirements.txt", "pytest.ini", "entrypoint.py"}:
        raise failure("RUNNER_IMAGE", "Incomplete image build manifest.")
    for name, digest in data["build_files"].items():
        _no_links(PROFILE_DIR / name)
        if hashlib.sha256((PROFILE_DIR / name).read_bytes()).hexdigest() != digest:
            raise failure("RUNNER_IMAGE", "Runner build inputs differ from the pinned image manifest.")
    inspected = json.loads(docker("image", "inspect", image))[0]
    if (inspected["Id"] != image or inspected["Config"]["User"] != "10001:10001"
            or inspected["Config"]["Entrypoint"] != ["python", "-s", "/runner/entrypoint.py"]):
        raise failure("RUNNER_IMAGE", "Unexpected runner image configuration.")
    return image


def parse_junit(value):
    if len(value) > 5 * 1024 * 1024 or b"<!DOCTYPE" in value.upper() or b"<!ENTITY" in value.upper():
        raise ValueError("Invalid or oversized JUnit")
    root = ET.fromstring(value)
    if root.tag not in ("testsuites", "testsuite"):
        raise ValueError("Invalid JUnit root")
    cases = list(root.iter("testcase"))
    if len(cases) > 10000:
        raise ValueError("Too many test cases")
    counts = dict(passed=0, failed=0, errors=0, skipped=0)
    for case in cases:
        key = "errors" if case.find("error") is not None else "failed" if case.find("failure") is not None else "skipped" if case.find("skipped") is not None else "passed"
        counts[key] += 1
    return JUnitCounts(**counts)


def create_arguments(image, path, report_id):
    if "," in str(path):
        raise failure("PATH_DENIED", "Docker bind source cannot contain a comma.")
    return ["create", "--pull=never", "--cidfile", str(path / "run.cid"),
            "--label", f"devagent.report={report_id}", "--network=none", "--user=10001:10001",
            "--cap-drop=ALL", "--security-opt=no-new-privileges=true", f"--security-opt=seccomp={SECCOMP}",
            "--read-only", "--cpus=1", "--memory=512m", "--memory-swap=512m", "--pids-limit=128",
            "--ulimit", "fsize=8388608:8388608", "--ulimit", "nofile=128:128", "--log-driver=none",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=67108864,mode=1777",
            "--tmpfs", "/results:rw,nosuid,nodev,noexec,size=8388608,uid=10001,gid=10001,mode=0700",
            "--mount", f"type=bind,src={path / 'workspace'},dst=/workspace,readonly",
            "--mount", f"type=bind,src={path / 'generated'},dst=/generated,readonly", image]


def _source_path(value):
    value = value.replace("\\", "/").lower().rstrip("/")
    prefix = "/run/desktop/mnt/host/"
    if value.startswith(prefix):
        value = value[len(prefix):]
        value = value[0] + ":" + value[1:]
    return value


def validate_container(info, image, path):
    cfg, host = info["Config"], info["HostConfig"]
    opts = host.get("SecurityOpt") or []
    policies = [o.split("=", 1)[1] for o in opts if o.startswith("seccomp=")]
    mounts = info.get("Mounts", [])
    expected = {_source_path(str(path / name)): dest for name, dest in (("workspace", "/workspace"), ("generated", "/generated"))}
    actual = {_source_path(m["Source"]): m["Destination"] for m in mounts if m["Type"] == "bind" and not m["RW"]}
    if (info["Image"] != image or cfg["User"] != "10001:10001" or host["NetworkMode"] != "none"
        or host.get("Privileged") or host.get("CapAdd") or {c.upper() for c in host.get("CapDrop", [])} != {"ALL"}
        or not host["ReadonlyRootfs"] or host["NanoCpus"] != 1_000_000_000 or host["Memory"] != 512 * 1024**2
        or host["MemorySwap"] != 512 * 1024**2 or host["PidsLimit"] != 128
        or not any(o in ("no-new-privileges", "no-new-privileges=true") for o in opts)
        or len(policies) != 1 or json.loads(policies[0]) != json.loads(SECCOMP.read_text())
        or len(mounts) != 2 or actual != expected
        or set(host.get("Tmpfs", {})) != {"/tmp", "/results"}
        or host["Tmpfs"]["/tmp"] != "rw,nosuid,nodev,noexec,size=67108864,mode=1777"
        or host["Tmpfs"]["/results"] != "rw,nosuid,nodev,noexec,size=8388608,uid=10001,gid=10001,mode=0700"
        or {(u["Name"], u["Soft"], u["Hard"]) for u in host.get("Ulimits", [])} != {("fsize", 8388608, 8388608), ("nofile", 128, 128)}
        or host.get("PidMode") or host.get("IpcMode") != "private" or host["LogConfig"]["Type"] != "none"
        or cfg.get("Entrypoint") != ["python", "-s", "/runner/entrypoint.py"] or cfg.get("Cmd")):
        raise failure("RUNNER_POLICY", "Created container does not meet the fixed sandbox policy.")
    # Image ENV is fixed; host keys are never supplied via -e/--env-file.
    allowed_env = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
                   "PYTHONDONTWRITEBYTECODE", "HOME", "TMPDIR", "PYTHONPATH"}
    if any(v.split("=", 1)[0] not in allowed_env for v in cfg.get("Env", [])):
        raise failure("RUNNER_POLICY", "Unexpected environment in test container.")


def run_pytest(report_id, *, context, profile="python311-basic", cancel=None):
    started = time.perf_counter()
    path, manifest = verified_artifact(report_id, context, profile)
    catalog = get_catalog()
    try:
        with catalog.read_locked(UUID(manifest["repository"]), context.user_id):
            pass
    finally:
        catalog.close()
    image = trusted_image()
    _no_links(path / "run.cid")
    if (path / "run.cid").exists():
        raise failure("EXECUTION_DENIED", "This artifact has already been submitted; create a new report.")
    cid, process, reader = None, None, None
    evidence, buffer, overflow = {}, bytearray(), threading.Event()
    outcome = None
    try:
        docker(*create_arguments(image, path, report_id))
        cid = (path / "run.cid").read_text().strip()
        if not re.fullmatch(r"[a-f0-9]{64}", cid):
            raise failure("RUNNER_ID", "Docker returned an invalid container ID.")
        info = json.loads(docker("inspect", cid))[0]
        validate_container(info, image, path)
        evidence.update(container_id=cid, image_id=image, user=info["Config"]["User"],
                        host_config=info["HostConfig"], mounts=info["Mounts"], environment=info["Config"]["Env"])
        process = subprocess.Popen(["docker", "start", "--attach", cid], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        def drain():
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                room = PROTOCOL_LIMIT - len(buffer)
                buffer.extend(chunk[:max(room, 0)])
                if len(chunk) > room:
                    overflow.set()
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        deadline = time.monotonic() + TIMEOUT_SECONDS
        stopped = None
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                stopped = "CANCELLED"
            elif time.monotonic() > deadline:
                stopped = "TIMEOUT"
            elif overflow.is_set():
                stopped = "OUTPUT_LIMIT"
            if stopped:
                docker("kill", cid)
                break
            overflow.wait(.05)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(timeout=5)
        info = json.loads(docker("inspect", cid))[0]
        evidence.update(state=info["State"], stop_reason=stopped)
        elapsed = (time.perf_counter() - started) * 1000
        if stopped == "TIMEOUT":
            outcome = ExecutionResult(execution_status="timeout", exit_code=info["State"]["ExitCode"], elapsed_ms=elapsed, log_summary="TIMEOUT: test container terminated.")
        elif stopped or info["State"]["OOMKilled"] or info["State"]["ExitCode"] != 0 or reader.is_alive() or overflow.is_set():
            outcome = ExecutionResult(execution_status="environment_error", exit_code=info["State"]["ExitCode"] or None, elapsed_ms=elapsed,
                                      log_summary="RUNNER_ABORTED: " + (stopped or ("OOM_KILLED" if info["State"]["OOMKilled"] else "WRAPPER_FAILURE")))
        else:
            try:
                packet = json.loads(buffer)
                if packet["schema"] != 1 or type(packet["exit_code"]) is not int:
                    raise ValueError()
                if packet["output_limit"]:
                    outcome = ExecutionResult(execution_status="environment_error", exit_code=packet["exit_code"],
                        elapsed_ms=elapsed, log_summary="OUTPUT_LIMIT: pytest exceeded 1 MiB output and was terminated.")
                    evidence["pytest_exit_code"] = packet["exit_code"]
                    return outcome
                counts = parse_junit(base64.b64decode(packet["junit"], validate=True))
                code = packet["exit_code"]
                status = "passed" if code == 0 and counts.passed > 0 and not counts.failed and not counts.errors else (
                    "test_failed" if code == 1 and counts.failed + counts.errors > 0 else "environment_error" if code not in (0, 5) else "unverified")
                outcome = ExecutionResult(execution_status=status, exit_code=code if status != "unverified" else None,
                                          counts=counts, elapsed_ms=elapsed, log_summary=redact(packet["log"][:12000]))
                evidence.update(pytest_exit_code=code, counts=counts.model_dump())
            except (ValueError, KeyError, TypeError, ET.ParseError):
                outcome = ExecutionResult(execution_status="environment_error", elapsed_ms=elapsed, log_summary="INVALID_JUNIT_OR_PROTOCOL: execution could not be verified.")
    finally:
        if cid is None and (path / "run.cid").is_file():
            _no_links(path / "run.cid")
            candidate = (path / "run.cid").read_text().strip()
            cid = candidate if re.fullmatch(r"[a-f0-9]{64}", candidate) else None
        try:
            if cid is not None:
                docker("rm", "--force", cid)  # Only the exact ID created by this invocation.
                evidence["removed"] = True
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
            if reader is not None:
                reader.join(timeout=5)
            if process is not None and process.stdout is not None and (reader is None or not reader.is_alive()):
                process.stdout.close()
            if outcome is not None:
                evidence["execution"] = outcome.model_dump(mode="json")
            (path / "execution_evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    return outcome
