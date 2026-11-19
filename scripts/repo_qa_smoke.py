"""Measured, read-only two-chunk probe; deliberately has no vector-store client."""

from contextlib import contextmanager
import json
import math
from pathlib import Path
import sys

from sqlalchemy import select, text

from backend.core.repo_access import GitRepository, RepositoryCatalog, failure
from backend.core.code_loader import load_repository
from backend.db.models import Repository, User
from scripts.resource_guard import run_guarded
from scripts.validate_rag_gpu import measure_phase


def run_smoke(user_id, repo_id, output):
    output = Path(output).resolve()
    guard = output.with_name(output.stem + "_guard.json")
    if output.exists() or guard.exists() or guard.with_suffix(".log").exists():
        raise ValueError("Evidence exists; choose a new output filename.")
    result = run_guarded([sys.executable, "-s", "-m", "scripts.repo_qa", "--user-id", str(user_id),
                          "smoke", "--repo-id", str(repo_id), "--output", str(output), "--worker"],
                         guard, timeout=600)
    print(json.dumps({"status": result["status"], "guard_evidence": str(guard),
                      "model_evidence": str(output) if output.exists() else None}))
    return 0 if result["status"] == "passed" else 1


def read_chunks(settings, user_id, repo_id):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            catalog._identity(connection)
            row = connection.execute(select(Repository.root_path).join(User, User.id == Repository.owner_id)
                .where(Repository.id == repo_id, Repository.owner_id == user_id, User.is_active.is_(True))).one_or_none()
            if row is None:
                raise failure("REPOSITORY_NOT_FOUND", "Repository is unavailable to this user.")
        git = GitRepository(Path(row.root_path), settings.repo_allowed_roots)
        commit = git.clean_head()
        chunks, summary = load_repository(repo_id, git, commit)
        # Exercise relatively long real source while retaining a distinct second block.
        chunks = sorted((c for c in chunks if c.source.file_path.lower().endswith(".py")),
                        key=lambda c: (-len(c.content.encode()), c.id))[:2]
        if len(chunks) != 2:
            raise failure("SMOKE_INPUT", "Two source chunks are required.")
        return git, commit, chunks, summary
    finally:
        catalog.close()


def smoke_worker(settings, user_id, repo_id, output):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = {"status": "running", "mode": "two_chunk_smoke", "repository": str(repo_id),
              "phases": [], "samples": [], "milvus_initialized": False, "database_writes": False,
              "vector_writes": False, "reranker_loaded": False, "colbert_output": False,
              "steady_sample_note": "Second one-chunk call, not a statistical steady-state benchmark."}
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream)

    def save():
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    @contextmanager
    def phase(name):
        result["current_phase"] = name
        save()
        try:
            with measure_phase(name, result["phases"]):
                yield
        finally:
            save()

    loading_attempted = False
    model = None
    try:
        git, commit, chunks, summary = read_chunks(settings, user_id, repo_id)
        result.update(commit=commit, parse_summary=summary)
        with phase("framework_import"):
            import torch
            import FlagEmbedding  # noqa: F401; measure actual framework import, not model weights.
            from FlagEmbedding.finetune.embedder.encoder_only.m3 import runner  # noqa: F401
            from backend.core.knowledge_base import BGEMEmbedder, fit_token_budget
            if not torch.cuda.is_available():
                raise failure("CUDA_REQUIRED", "GPU smoke requires CUDA; no CPU fallback.")
            torch.cuda.mem_get_info()  # Include CUDA initialization in the framework phase.
        with phase("model_load"):
            loading_attempted = True
            model = BGEMEmbedder.get_instance()
        chunks = [max(fit_token_budget([chunk], model.tokenizer), key=lambda c: len(c.content.encode()))
                  for chunk in chunks]
        for name, chunk in zip(("first_inference", "steady_inference"), chunks):
            with phase(name):
                dense, sparse = model.encode([chunk.content], batch_size=1)
                if (len(dense) != 1 or len(dense[0]) != 1024 or not all(math.isfinite(x) for x in dense[0])
                        or len(sparse) != 1 or not sparse[0]
                        or not all(isinstance(k, int) and k >= 0 and math.isfinite(v) and v > 0 for k, v in sparse[0].items())):
                    raise failure("INVALID_EMBEDDING", "Invalid smoke dense/sparse vectors.")
                result["samples"].append({"chunk_id": chunk.id, "source": chunk.source.model_dump(mode="json"),
                                          "dense_dimension": len(dense[0]), "sparse_nonzero": len(sparse[0])})
                del dense, sparse
        git.ensure_unchanged(commit)
        result["status"] = "passed"
    except Exception as exc:
        result.update(status="failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", None))
    finally:
        model = None
        try:
            if loading_attempted:
                from backend.core.knowledge_base import release_models
                release_models()
        except Exception as exc:
            result.update(status="failed", cleanup_error_type=type(exc).__name__)
        finally:
            save()
    return 0 if result["status"] == "passed" else 1
