"""Small real-source evaluation; runs existing Agents without replacing model outputs."""
import argparse
import asyncio
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from getpass import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evaluation/datasets/oss_python_v1"
PHASES = ("review", "test_gen", "reproduce", "repo_qa", "bug_locator")
AGENTS = {"review": "code_review", "test_gen": "test_gen", "repo_qa": "repo_qa", "bug_locator": "bug_locator"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def dataset():
    return read(DATA / "dataset.json")


def phase_cases(phase):
    cases = [c for c in dataset()["cases"] if c["agent"] == AGENTS[phase]]
    selection = os.environ.get("DEVAGENT_EVAL_CASES")
    if selection:
        ids = selection.split(",")
        if len(ids) != len(set(ids)) or not set(ids) <= {c["id"] for c in cases}:
            raise ValueError("Select unique frozen cases belonging to this Agent")
        cases = [c for c in cases if c["id"] in ids]
    return cases


def verify_dataset_assets():
    freeze = read(DATA / "freeze.json")
    for name, expected in freeze["files"].items():
        if hashlib.sha256((DATA / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Frozen evaluation input changed: " + name)


def snapshot(commit):
    for entry in dataset()["repositories"][0]["snapshots"].values():
        if entry["commit"] == commit:
            root = ROOT / entry["local_path"]
            actual = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            dirty = subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"], text=True)
            if actual != commit or dirty:
                raise ValueError("Evaluation snapshot must be clean and at the frozen commit")
            return root
    raise ValueError("No fixed snapshot for this commit")


@contextmanager
def sequential_model_lifetime():
    """Same real models/algorithms; discard the embedding cache before loading ranking."""
    from backend.core.knowledge_base import BGEMEmbedder, MODEL_LOCK, release_models
    from backend.core.reranker import BGEReranker
    original = BGEReranker.get_instance
    def load(cls):
        with MODEL_LOCK:
            if BGEMEmbedder._instance is not None:
                release_models()
            return original()
    with patch.object(BGEReranker, "get_instance", classmethod(load)):
        yield


@contextmanager
def repository(commit, record):
    """Reuse the established real PostgreSQL rollback-fixture pattern and app role."""
    from sqlalchemy import create_engine, insert, text
    from backend.config import get_settings
    from backend.db.models import User
    from backend.core.repo_access import RepositoryCatalog
    from backend.core import test_context, test_runner
    from backend.agents.repo_qa import nodes as qa_nodes
    from backend.agents.bug_locator import nodes as bug_nodes
    settings = get_settings()
    password = os.environ.get("DEVAGENT_EVAL_OWNER_PASSWORD")
    if not password:
        raise ValueError("Process-only evaluation Owner credential required")
    engine = create_engine(settings.database_url.set(drivername="postgresql+psycopg", username="eduagent_user", password=password), hide_parameters=True)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                user = uuid4()
                connection.execute(insert(User).values(id=user, username="oss_" + uuid4().hex,
                    password_hash="rollback-fixture-not-a-login"))
                connection.execute(text("SET LOCAL ROLE devagent_user"))
                record["runtime_role"] = connection.scalar(text("SELECT current_user"))
                assert record["runtime_role"] == "devagent_user"
                class BorrowedConnection:
                    def execute(self, *a, **kw): return connection.execute(*a, **kw)
                    def scalar(self, *a, **kw): return connection.scalar(*a, **kw)
                    def commit(self): pass
                    def rollback(self): pass
                class BorrowedEngine:
                    @contextmanager
                    def connect(self): yield BorrowedConnection()
                    def dispose(self): pass
                borrowed = BorrowedEngine()
                def catalog(): return RepositoryCatalog(settings, engine=borrowed)
                repo = catalog().register(snapshot(commit), "oss_" + uuid4().hex, user)
                record.update(repository=str(repo), user_id=str(user), commit=commit,
                              catalog_injection="Real shared SQL connection only; no model/vector substitutions")
                with ExitStack() as stack:
                    for module in (test_context, test_runner, qa_nodes, bug_nodes):
                        stack.enter_context(patch.object(module, "get_catalog", catalog))
                    yield repo, user, catalog
            finally:
                transaction.rollback()
                record["database_cleanup"] = "temporary_user_and_repository_rolled_back"
    finally:
        engine.dispose()


def source_checks(response, commit, repository_id=None):
    """Check actual public SourceRefs against the immutable local Git snapshot."""
    data = response.get("data") or {}
    refs = list(data.get("sources", []))
    for candidate in data.get("candidates", []):
        refs.extend([candidate["location"], *candidate["evidence_refs"]])
    root = snapshot(commit)
    checks = []
    for ref in refs:
        path = Path(ref["file_path"])
        if path.is_absolute() or ".." in path.parts:
            checks.append(False)
            continue
        source = subprocess.check_output(["git", "-C", str(root), "show", commit + ":" + path.as_posix()]).decode("utf-8")
        lines = source.split("\n")
        excerpt = "\n".join(lines[ref["start_line"] - 1:ref["end_line"]])
        checks.append(ref["commit"] == commit and (repository_id is None or ref["repository"] == str(repository_id))
                      and 1 <= ref["start_line"] <= ref["end_line"] <= len(lines)
                      and hashlib.sha256(excerpt.encode()).hexdigest() == ref["content_hash"])
    return {"references_checked": len(checks), "exact_span_hash_matches": sum(checks),
            "note": "No references is not a successful answer; partial-line chunks may require row-level inspection."}


def preserve_artifact(artifact, folder):
    """Keep generated tests and trusted execution evidence beside the benchmark output."""
    from backend.core.test_context import artifact_directory
    source = artifact_directory(artifact["report_id"])
    target = folder / "artifacts" / str(artifact["report_id"])
    target.mkdir(parents=True, exist_ok=False)
    code = source / "generated/test_generated.py"
    if hashlib.sha256(code.read_bytes()).hexdigest() != artifact["content_hash"]:
        raise ValueError("Artifact hash changed; do not score it")
    shutil.copyfile(code, target / "test_generated.py.txt")  # Archive only; never pytest-discover generated code here.
    for name in ("manifest.json", "execution_evidence.json"):
        if (source / name).is_file(): shutil.copyfile(source / name, target / name)
    return target.relative_to(ROOT).as_posix()


REPRO_CODE = '''import json, traceback
from src.itsdangerous import TimestampSigner, BadTimeSignature

def test_upstream_future_timestamp_regression():
    signed = b"value.TgPVoaGhoQ.AGBfQ6G6cr07byTRt0zAdPljHOY"
    try:
        TimestampSigner("secret-key").unsign(signed)
    except Exception as exc:
        print("OSS_TRACE=" + json.dumps({"type":type(exc).__name__,"traceback":traceback.format_exc()}))
        assert isinstance(exc, BadTimeSignature), "Upstream regression: datetime range error escaped"
        assert "Malformed" in str(exc)
        assert exc.date_signed is None
    else:
        assert False, "Malformed signature must fail"
'''


def reproduce(commit, record, output):
    from backend.agents.contracts import ExecutionContext
    from backend.agents.test_gen.state import TestGenInput
    from backend.core import test_context, test_runner
    with repository(commit, record) as (repo, user, _):
        context = ExecutionContext(user_id=user, session_id=uuid4(), request_id=uuid4())
        request = TestGenInput(repo_id=repo, commit=commit, path="src/itsdangerous/timed.py",
                               expected_behavior="Upstream PR296 timestamp regression, unchanged input.")
        target = test_context.load_target(request, context)
        artifact = test_context.save_artifact(request, context, target, REPRO_CODE)
        execution = test_runner.run_pytest(context.request_id, context=context)
        result = {"commit": commit, "artifact": artifact, "execution": execution.model_dump(mode="json"),
                  "harness_origin": "assistant_authored_using_exact_upstream_regression_token", "source_modified": False,
                  "preserved_artifact": preserve_artifact(artifact, output.parent)}
        if execution.execution_status == "test_failed":
            line = next(line for line in execution.log_summary.splitlines() if line.startswith("OSS_TRACE="))
            captured = json.loads(line[len("OSS_TRACE="):])
            if captured["type"] not in ("ValueError", "OSError"):
                raise ValueError("Unexpected failure; do not substitute a traceback")
            raw = captured["traceback"]
            normalized = raw.replace('File "/workspace/', 'File "')
            result.update(captured=captured, normalization="Strip /workspace/ File prefix only")
            for name, value in (("bug296_reproduced_raw.txt", raw), ("bug296_reproduced_normalized.txt", normalized)):
                path = DATA / "sources" / name
                if path.exists() and path.read_text(encoding="utf-8") != value:
                    raise ValueError("Existing reproduction differs; preserve it and investigate")
                if not path.exists(): path.write_text(value, encoding="utf-8", newline="\n")
        record.setdefault("captures", []).append(result)
        write(output, record)
        return execution.execution_status


async def worker(phase, output):
    from backend.config import get_settings
    from backend.core.logger import configure_logging
    from backend.core.knowledge_base import release_models
    settings = get_settings()
    configure_logging(settings)
    record = {"phase": phase, "execution_status": "running", "cases": [], "mock_models": False,
              "provider_model": settings.deepseek_model_chat, "dataset_sha256": hashlib.sha256((DATA / "dataset.json").read_bytes()).hexdigest()}
    record["evaluator_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    record["public_model_parameters"] = {"temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens, "timeout_seconds": settings.llm_timeout_seconds,
        "rag_relevance_threshold": settings.rag_relevance_threshold}
    started = time.perf_counter()
    kb = None
    resources = ExitStack()
    if phase in ("repo_qa", "bug_locator"):
        resources.enter_context(sequential_model_lifetime())
        record["runtime_model_lifetime"] = "Release real BGE cache before loading real reranker; no vectors/scores/answers substituted"
    try:
        write(output, record)
        if phase == "review":
            from scripts.review_diff import review_patch
            for case in [c for c in dataset()["cases"] if c["agent"] == "code_review"]:
                begin = time.perf_counter()
                response = await review_patch((DATA / case["input_file"]).read_text(encoding="utf-8"))
                value = response.model_dump(mode="json")
                record["cases"].append({"id": case["id"], "seconds": round(time.perf_counter() - begin, 3), "response": value})
                write(output, record)
        elif phase == "bug_path_guard":
            # Original production paths can be evaluated before the model/index boundary.
            from backend.agents.contracts import ExecutionContext
            from backend.agents.bug_locator.state import BugLocatorInput
            from scripts.bug_locator import diagnose
            case = next(c for c in dataset()["cases"] if c["id"] == "bug296_reproduced")
            with repository(case["commit"], record) as (repo, user, _):
                context = ExecutionContext(user_id=user, session_id=uuid4(), request_id=uuid4())
                begin = time.perf_counter()
                response = await diagnose(BugLocatorInput(repo_id=repo, commit=case["commit"],
                    traceback=(DATA/case["raw_input_file"]).read_text(encoding="utf-8")), context)
                assert response.status == "partial" and not response.data.candidates
                record["cases"].append({"id": case["id"], "seconds": round(time.perf_counter()-begin,3),
                    "response": response.model_dump(mode="json"), "evaluation_scope": "captured_container_path_guard_only",
                    "input_kind": "captured_traceback", "input_sha256": case["raw_input_sha256"],
                    "root_cause_identified": False, "index_built": False, "model_factory_imported":
                    "backend.core.llm_factory" in sys.modules})
        elif phase == "reproduce":
            snapshots = dataset()["repositories"][0]["snapshots"]
            before = reproduce(snapshots["bug296"]["commit"], record, output)
            after = reproduce(snapshots["fixed"]["commit"], record, output)
            record["unchanged_test_hash"] = hashlib.sha256(REPRO_CODE.encode()).hexdigest()
            record["reproduction_verified"] = before == "test_failed" and after == "passed"
            if not record["reproduction_verified"]: raise ValueError("Upstream before/after reproduction was not verified")
        else:
            from backend.agents.contracts import ExecutionContext
            from backend.core.knowledge_base import KnowledgeBaseClient, index_repository
            cases = phase_cases(phase)
            record["selected_cases"] = [c["id"] for c in cases]
            # Distinct immutable commits require their own real index and transaction.
            for commit in dict.fromkeys(c["commit"] for c in cases):
                transaction_record = {}
                record.setdefault("repositories", []).append(transaction_record)
                with repository(commit, transaction_record) as (repo, user, catalog):
                    record.update(active_repository=str(repo), active_commit=commit)
                    write(output, record)
                    try:
                        if phase in ("repo_qa", "bug_locator"):
                            record["active_step"] = "indexing_real_snapshot"
                            write(output, record)
                            kb = KnowledgeBaseClient(settings)
                            begin = time.perf_counter()
                            transaction_record["index"] = index_repository(repo, user, catalog(), kb)
                            transaction_record["index_seconds"] = round(time.perf_counter() - begin, 3)
                            release_models()
                            write(output, record)
                        for case in [c for c in cases if c["commit"] == commit]:
                            if case.get("capture_required") and not (DATA / case["input_file"]).exists():
                                record["cases"].append({"id": case["id"], "execution_status": "blocked_missing_real_capture"})
                                continue
                            context = ExecutionContext(user_id=user, session_id=uuid4(), request_id=uuid4())
                            record.update(active_step="agent_request", active_case=case["id"])
                            write(output, record)
                            begin = time.perf_counter()
                            if phase == "test_gen":
                                from scripts.test_gen import generate
                                from backend.agents.test_gen.state import TestGenInput
                                request = TestGenInput(repo_id=repo, session_id=context.session_id, commit=commit,
                                    path=case["path"], symbol=case["symbol"], expected_behavior=case["expected_behavior"])
                                response = await generate(request, context)
                            elif phase == "repo_qa":
                                from scripts.repo_qa import ask_question
                                from backend.agents.repo_qa import nodes as qa_nodes
                                actual_prepare = qa_nodes.prepare_retrieval
                                traces = []
                                def observed(*a):
                                    result = actual_prepare(*a)
                                    traces.append({"ranked_chunks": result["ranked_chunks"],
                                                   "retrieval_metadata": result["retrieval_metadata"]})
                                    return result
                                with patch.object(qa_nodes, "prepare_retrieval", observed):
                                    response = await ask_question(repo, case["question"], user)
                            else:
                                from scripts.bug_locator import diagnose
                                from backend.agents.bug_locator.state import BugLocatorInput
                                request = BugLocatorInput(repo_id=repo, session_id=context.session_id, commit=commit,
                                    traceback=(DATA / case["input_file"]).read_text(encoding="utf-8"))
                                response = await diagnose(request, context)
                            value = response.model_dump(mode="json")
                            item = {"id": case["id"], "seconds": round(time.perf_counter() - begin, 3), "response": value,
                                    "input_kind": case["input_kind"]}
                            if phase != "test_gen": item["citation_checks"] = source_checks(value, commit, repo)
                            elif value.get("data", {}).get("artifact"):
                                item["preserved_artifact"] = preserve_artifact(value["data"]["artifact"], output.parent)
                            if phase == "repo_qa": item["retrieval_trace"] = traces[-1] if traces else None
                            record["cases"].append(item)
                            release_models()
                            write(output, record)
                    finally:
                        if kb is not None:
                            try:
                                kb.delete_repository(repo)
                                kb.flush()
                                transaction_record["vector_cleanup"] = "own_uuid_removed"
                            finally:
                                kb.close()
                                kb = None
        record["execution_status"] = "completed"  # Agent response.status remains the business outcome.
    except Exception as exc:
        record.update(execution_status="runner_failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", None))
        chain = []
        current = exc
        while current is not None and len(chain) < 6:
            chain.append({"type": type(current).__name__, "code": getattr(current, "code", None)})
            current = current.__cause__ or current.__context__
        record["error_chain"] = chain
    finally:
        try:
            module = sys.modules.get("backend.core.llm_factory")
            if module is not None: await module.LLMFactory.aclose()
        finally:
            try:
                release_models()
            finally:
                resources.close()
                torch = sys.modules.get("torch")
                if torch is not None and torch.cuda.is_initialized():
                    record["cuda_peak_allocated_mib"] = round(torch.cuda.max_memory_allocated()/2**20, 2)
                    record["cuda_peak_reserved_mib"] = round(torch.cuda.max_memory_reserved()/2**20, 2)
                record["seconds"] = round(time.perf_counter() - started, 3)
                write(output, record)
    return 0 if record["execution_status"] == "completed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=(*PHASES, "bug_path_guard", "all"), default="all")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.chdir(ROOT)
    verify_dataset_assets()
    if args.worker:
        if args.phase == "all" or args.output is None: parser.error("A worker needs one phase and its output")
        args.output = args.output.resolve()
        if not args.output.is_relative_to(ROOT / "evaluation/results") or args.output.exists():
            parser.error("A worker requires a new evidence file inside evaluation/results.")
        return asyncio.run(worker(args.phase, args.output))
    from scripts.resource_guard import run_guarded
    phases = PHASES if args.phase == "all" else (args.phase,)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    folder = ROOT / "evaluation/results" / ("oss_" + today.strftime("%Y%m%d") + "_" + uuid4().hex[:10])
    folder.mkdir(parents=True, exist_ok=False)
    record = {"date": today.isoformat(), "dataset": "oss_python_v1", "phases": [], "agent_code_modified": False,
              "dataset_sha256": hashlib.sha256((DATA / "dataset.json").read_bytes()).hexdigest(),
              "model_substitution": False, "note": "Supervisor success means process exit, not Agent accuracy."}
    previous = os.environ.get("DEVAGENT_EVAL_OWNER_PASSWORD")
    try:
        if any(p != "review" for p in phases) and not previous:
            os.environ["DEVAGENT_EVAL_OWNER_PASSWORD"] = getpass("eduagent_user Owner password (temporary rollback fixtures only): ")
        for phase in phases:
            result = run_guarded([sys.executable, "-X", "utf8", "-m", "evaluation.runner", "--worker", "--phase", phase,
                "--output", str(folder / (phase + "_results.json"))], folder / (phase + "_guard.json"),
                timeout=900)
            record["phases"].append({"phase": phase, "supervisor": result})
            write(folder / "run_manifest.json", record)
            print(json.dumps({"phase": phase, **result}), flush=True)
    finally:
        if previous is None: os.environ.pop("DEVAGENT_EVAL_OWNER_PASSWORD", None)
        else: os.environ["DEVAGENT_EVAL_OWNER_PASSWORD"] = previous
    print(str(folder), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
