"""Real Docker trace fixtures and existing BGE/Milvus/DeepSeek diagnostic chain."""
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import pytest

from backend.agents.bug_locator import nodes
from backend.agents.bug_locator.state import BugLocatorInput as BugInput
from backend.agents.contracts import ExecutionContext
from backend.agents.test_gen.state import TestGenInput as GenInput
from backend.config import PROJECT_ROOT
from backend.core.knowledge_base import KnowledgeBaseClient, index_repository, release_models
from backend.core.repo_access import RepositoryCatalog, GitRepository
from backend.core import test_context, test_runner
from backend.core.traceback_parser import parse_traceback
from scripts.bug_locator import diagnose
from test_test_gen_integration import repository_context

pytestmark = pytest.mark.integration
ENABLED = os.environ.get("DEVAGENT_RUN_LIVE_BUG_LOCATOR") == "1"
CASES = {"key_error": ("KeyError", "lookup_name"), "none_value": ("AttributeError", "lowercase_name"),
         "index_error": ("IndexError", "first_item"), "type_error": ("TypeError", "add_tax"),
         "missing_file": ("FileNotFoundError", "load_config")}


def write_record(name, value):
    path = PROJECT_ROOT / "docs/environment_checks" / name
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture
def bug_context(repository_context, monkeypatch):
    from test_test_gen_integration import commit_fixture
    ctx = repository_context
    (ctx.root / "faults.py").write_bytes((PROJECT_ROOT / "examples/bug_repo/faults.py").read_bytes())
    # Existing commit helper stages accounts.py only; the new public file is explicitly staged here.
    import subprocess
    subprocess.run(["git", "-C", str(ctx.root), "add", "faults.py"], check=True, capture_output=True, timeout=15)
    commit_fixture(ctx.root, "Add public fault demo")
    ctx.commit = GitRepository(ctx.root, ctx.settings.repo_allowed_roots).clean_head()
    class BorrowedConnection:
        def execute(self, *a, **kw): return ctx.connection.execute(*a, **kw)
        def scalar(self, *a, **kw): return ctx.connection.scalar(*a, **kw)
        def commit(self): pass
        def rollback(self): pass
    class BorrowedEngine:
        @contextmanager
        def connect(self): yield BorrowedConnection()
        def dispose(self): pass
    ctx.catalog = RepositoryCatalog(ctx.settings, engine=BorrowedEngine())
    monkeypatch.setattr(nodes, "get_catalog", lambda: RepositoryCatalog(ctx.settings, engine=BorrowedEngine()))
    return ctx


@pytest.mark.skipif(not ENABLED, reason="Explicit Bug Locator model/Docker acceptance opt-in required")
def test_generate_five_actual_tracebacks_in_docker(bug_context):
    ctx = bug_context
    context = ExecutionContext(user_id=ctx.user_id, session_id=uuid4(), request_id=uuid4())
    request = GenInput(repo_id=ctx.repo_id, commit=ctx.commit, path="faults.py", expected_behavior="Capture intentional demo exceptions.")
    code = '''import json, traceback
from pathlib import Path
def test_capture_actual_tracebacks():
    namespace = {"__name__":"public_fault_demo"}
    exec(compile(Path("/workspace/faults.py").read_text(), "faults.py", "exec"), namespace)
    reports = {}
    for case in ("key_error", "none_value", "index_error", "type_error", "missing_file"):
        try:
            namespace["run_case"](case)
        except Exception:
            reports[case] = traceback.format_exc()
    print("BUG_TRACES_JSON=" + json.dumps(reports))
    assert False, "Intentional capture failure: exposes captured stdout in the bounded log"
'''
    target = test_context.load_target(request, context)
    artifact = test_context.save_artifact(request, context, target, code)
    result = test_runner.run_pytest(context.request_id, context=context)
    assert result.execution_status == "test_failed", result.model_dump()
    marker = next(line[len("BUG_TRACES_JSON="):] for line in result.log_summary.splitlines() if line.startswith("BUG_TRACES_JSON="))
    reports = json.loads(marker)
    directory = PROJECT_ROOT / "examples/tracebacks"
    directory.mkdir(exist_ok=True)
    for case, value in reports.items():
        parsed = parse_traceback(value)
        assert parsed["exception"]["type"] == CASES[case][0] and len(parsed["frames"]) >= 3
        path = directory / (case + ".txt")
        if path.exists() and path.read_text(encoding="utf-8") != value:
            raise AssertionError("Trace fixture exists with different content; preserve it and review manually")
        path.write_text(value, encoding="utf-8", newline="\n")
    write_record("s5_actual_tracebacks.json", {"source_sha256": hashlib.sha256((ctx.root/"faults.py").read_bytes()).hexdigest(),
        "artifact": artifact, "container_execution": result.model_dump(mode="json"), "cases": {k: v[0] for k,v in CASES.items()},
        "host_source_execution": False, "mock_tracebacks": False})


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("DEVAGENT_RUN_BUG_STORAGE_CHECKS") != "1", reason="Explicit read-only guarded-branch acceptance opt-in required")
async def test_real_guarded_partial_cases_without_models(bug_context, monkeypatch):
    ctx = bug_context
    def forbidden_model(*args):
        raise AssertionError("Guarded partial branches must not load or invoke models")
    monkeypatch.setattr(nodes, "get_diagnosis_model", forbidden_model)
    monkeypatch.setattr(nodes.BGEMEmbedder, "get_instance", forbidden_model)
    trace = (PROJECT_ROOT/"examples/tracebacks/key_error.txt").read_text(encoding="utf-8")
    cases = {"outside": 'Traceback (most recent call last):\n  File "/outside/private/faults.py", line 6, in lookup_name\nKeyError: name',
             "unknown_file": 'Traceback (most recent call last):\n  File "absent.py", line 1, in absent\nTypeError: no matching code',
             "unparsed": "INFO service completed normally", "unknown_commit": trace, "index_not_ready": trace}
    results=[]
    for name,value in cases.items():
        context=ExecutionContext(user_id=ctx.user_id,session_id=uuid4(),request_id=uuid4())
        response=await diagnose(BugInput(repo_id=ctx.repo_id,traceback=value,commit="0"*40 if name=="unknown_commit" else ctx.commit),context)
        results.append({"case":name,"response":response.model_dump(mode="json")})
        assert response.status=="partial" and not response.data.candidates
        assert "/outside/private" not in response.model_dump_json()
    write_record("s5_bug_locator_guarded_results.json",{"cases":results,"model_invocations":0,"actual_postgres_role":"devagent_user","mock_diagnoses":False})


@pytest.mark.asyncio
@pytest.mark.skipif(not ENABLED, reason="Explicit Bug Locator model/Docker acceptance opt-in required")
async def test_real_existing_rag_and_deepseek_five_diagnoses(bug_context, monkeypatch):
    from backend.core.logger import configure_logging
    from scripts.validate_rag_gpu import ResourceSampler, snapshot
    ctx = bug_context
    configure_logging(ctx.settings)
    assert hashlib.sha256((ctx.root/"faults.py").read_bytes()).hexdigest() == json.loads(
        (PROJECT_ROOT/"docs/environment_checks/s5_actual_tracebacks.json").read_text())["source_sha256"]
    kb, torch, sampler = None, None, None
    started = time.perf_counter()
    result_name = os.environ.get("DEVAGENT_BUG_RESULT_NAME", "s5_bug_locator_live.json")
    if Path(result_name).name != result_name or not result_name.endswith(".json"):
        raise ValueError("Result name must be a plain JSON filename in environment_checks")
    if (PROJECT_ROOT/"docs/environment_checks"/result_name).exists():
        raise ValueError("Evidence exists; choose a new DEVAGENT_BUG_RESULT_NAME")
    record = {"mock_models": False, "model": ctx.settings.deepseek_model_chat, "cases": [], "negatives": [],
              "repository":str(ctx.repo_id),"user_id":str(ctx.user_id),"commit":ctx.commit,
              "status":"running","phase":"connect_existing_services"}
    selected_cases = os.environ.get("DEVAGENT_BUG_CASES", ",".join(CASES)).split(",")
    if not selected_cases or len(set(selected_cases)) != len(selected_cases) or any(c not in CASES for c in selected_cases):
        raise ValueError("Select existing, unique real traceback cases only")
    record.update(selected_cases=selected_cases, resource_profile="standard_cached")
    write_record(result_name,record)
    actual_prepare = nodes.prepare_context
    actual_model = nodes.get_diagnosis_model
    retrievals, model_calls = [], []
    def measured_prepare(*a):
        result = actual_prepare(*a)
        retrievals.append(result.get("retrieval", {}))
        return result
    def counted_model():
        model_calls.append(1)
        return actual_model()
    monkeypatch.setattr(nodes, "prepare_context", measured_prepare)
    monkeypatch.setattr(nodes, "get_diagnosis_model", counted_model)
    try:
        import psutil
        available = psutil.virtual_memory().available
        record["available_ram_before_models_mib"] = round(available/2**20,2)
        kb = KnowledgeBaseClient(ctx.settings)
        import torch
        sampler = ResourceSampler().start()
        if torch.cuda.is_available(): torch.cuda.reset_peak_memory_stats()
        record["phase"]="index_public_fixture"
        write_record(result_name,record)
        phase = time.perf_counter()
        record["index"] = await asyncio.to_thread(index_repository, ctx.repo_id, ctx.user_id, ctx.catalog, kb)
        record["index_seconds"] = round(time.perf_counter()-phase,3)
        record["phase"]="diagnose"
        for case, (kind, function) in CASES.items():
            if case not in selected_cases:
                continue
            record["phase"] = "diagnose_" + case
            write_record(result_name, record)
            trace = (PROJECT_ROOT/"examples/tracebacks"/(case+".txt")).read_text(encoding="utf-8")
            context = ExecutionContext(user_id=ctx.user_id, session_id=uuid4(), request_id=uuid4())
            request = BugInput(repo_id=ctx.repo_id, session_id=context.session_id, traceback=trace,
                               commit=None if case == "none_value" else ctx.commit)
            phase = time.perf_counter()
            response = await diagnose(request, context)
            record["cases"].append({"case": case, "seconds": round(time.perf_counter()-phase,3), "retrieval": retrievals[-1],
                "response": response.model_dump(mode="json")})
            record["model_invocations"] = len(model_calls)
            write_record(result_name, record)
            assert response.status == "done", response.model_dump()
            assert response.data.exception.type == kind
            refs = [s for c in response.data.candidates for s in [c.location,*c.evidence_refs]]
            assert refs and all(s.repository == ctx.repo_id and s.commit == ctx.commit for s in refs)
            assert any(s.symbol == function and s.file_path == "faults.py" for s in refs)
            assert all(c.uncertainty for c in response.data.candidates)
        negatives = {"outside": 'Traceback (most recent call last):\n  File "/outside/private/faults.py", line 6, in lookup_name\nKeyError: name',
            "unknown_file": 'Traceback (most recent call last):\n  File "absent.py", line 1, in absent\nTypeError: no matching code',
            "unparsed": 'INFO service completed; no exception was reported',
            "unknown_commit": (PROJECT_ROOT/"examples/tracebacks/key_error.txt").read_text(encoding="utf-8")}
        for name, value in negatives.items():
            before_calls = len(model_calls)
            context = ExecutionContext(user_id=ctx.user_id, session_id=uuid4(), request_id=uuid4())
            response = await diagnose(BugInput(repo_id=ctx.repo_id, traceback=value, commit="0"*40 if name=="unknown_commit" else ctx.commit), context)
            record["negatives"].append({"case":name,"response":response.model_dump(mode="json"),"model_called":len(model_calls)!=before_calls})
            write_record(result_name,record)
            assert response.status == "partial" and not response.data.candidates and len(model_calls)==before_calls
            assert "/outside/private" not in response.model_dump_json()
        record["status"] = "passed"
    except BaseException as exc:
        record.update(status="failed",error_type=type(exc).__name__,error_code=getattr(exc,"code",None))
        chain=[]
        current=exc
        while current is not None and len(chain)<6:
            chain.append(type(current).__name__)
            current=current.__cause__ or current.__context__
        record["error_chain_types"]=chain
        raise
    finally:
        if sampler is not None:
            sampler.finish()
            record.update(peak_rss_mib=round(sampler.peak_rss/2**20,2),minimum_available_ram_mib=round(sampler.minimum_ram/2**20,2))
        record.update(total_seconds=round(time.perf_counter()-started,3),model_invocations=len(model_calls))
        if torch is not None and torch.cuda.is_available():
            record.update(resources_after=snapshot(torch),peak_cuda_allocated_mib=round(torch.cuda.max_memory_allocated()/2**20,2),
                          peak_cuda_reserved_mib=round(torch.cuda.max_memory_reserved()/2**20,2))
        try:
            if kb is not None:
                kb.delete_repository(ctx.repo_id)
                kb.flush()
                record["cleanup"]="own_uuid_vectors_removed"
        except Exception as cleanup_error:
            record.update(cleanup="pending_service_recovery",cleanup_error_type=type(cleanup_error).__name__)
        finally:
            try:
                if kb is not None: kb.close()
            finally:
                release_models()
                write_record(result_name,record)
