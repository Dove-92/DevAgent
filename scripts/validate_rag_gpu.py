"""Real local-model GPU probe with RAM/VRAM measurements; no DB or provider calls."""

import argparse
from contextlib import contextmanager
import gc
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psutil


from backend.core.resources import ResourceSampler, snapshot, measure_phase


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("bge", "reranker"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output exists; retain it and select a new record path.")
    result = {"date": datetime.now(timezone(timedelta(hours=8))).date().isoformat(), "model": args.model, "real_weights": True,
              "database_calls": False, "provider_calls": False, "status": "running"}
    sampler = ResourceSampler().start()
    model = None
    module = None
    torch = None
    started = time.perf_counter()
    try:
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA unavailable; GPU probe does not fall back to CPU")
        result.update(torch=torch.__version__, gpu=torch.cuda.get_device_name(), before=snapshot(torch))
        torch.cuda.reset_peak_memory_stats()
        from backend.core.knowledge_base import BGEMEmbedder, release_models
        from backend.core.reranker import BGEReranker
        loading = time.perf_counter()
        model = BGEMEmbedder.get_instance() if args.model == "bge" else BGEReranker.get_instance()
        torch.cuda.synchronize()
        result.update(load_seconds=round(time.perf_counter() - loading, 3), after_load=snapshot(torch))
        result["phase"] = "loaded"
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        inference = time.perf_counter()
        if args.model == "bge":
            dense, sparse = model.encode(["def create(username):\n    raise ValueError('duplicate username')", "Retry HTTP 429 at most twice."], batch_size=1)
            q_dense, q_sparse = model.encode_query("How are duplicate usernames rejected?")
            module = model._model.model
            result["inference"] = {"dense_dimensions": [len(v) for v in dense], "sparse_nonzero": [len(v) for v in sparse],
                                   "query_dense_dimension": len(q_dense), "query_sparse_nonzero": len(q_sparse)}
        else:
            from backend.core.code_loader import make_chunk
            repo = uuid4()
            chunks = [make_chunk(repo, "a" * 40, "accounts.py", "create", 1, 2,
                                 "def create(username):\n    raise ValueError('duplicate username')"),
                      make_chunk(repo, "a" * 40, "retry.py", "retry", 1, 1, "def retry(): return 429")]
            ranked, score = model.rerank_with_confidence("How are duplicate usernames rejected?", chunks)
            module = model._model.model
            result["inference"] = {"scores": [r.score for r in ranked], "top_file": ranked[0].chunk.source.file_path,
                                   "top_score": score}
        torch.cuda.synchronize()
        result.update(inference_seconds=round(time.perf_counter() - inference, 3), after_inference=snapshot(torch),
            parameter_devices=sorted({str(p.device) for p in module.parameters()}),
            parameter_dtypes=sorted({str(p.dtype) for p in module.parameters()}))
        result["phase"] = "inferred_before_release"
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if result["parameter_devices"] != ["cuda:0"]:
            raise RuntimeError("Some model parameters did not execute on the expected GPU")
        result["status"] = "passed"
        module = None
    except Exception as exc:
        result.update(status="failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", None),
                      error=str(exc)[:1500])  # Model-only probe: no credentials/LLM responses are logged.
    finally:
        if torch is not None and torch.cuda.is_initialized():
            result.update(peak_cuda_allocated_mib=round(torch.cuda.max_memory_allocated() / 2**20, 2),
                          peak_cuda_reserved_mib=round(torch.cuda.max_memory_reserved() / 2**20, 2))
        model = None
        module = None
        gc.collect()
        from backend.core.knowledge_base import release_models
        release_models()
        if torch is not None and torch.cuda.is_initialized():
            result["after_release"] = snapshot(torch)
        sampler.finish()
        result.update(total_seconds=round(time.perf_counter() - started, 3), peak_rss_mib=round(sampler.peak_rss / 2**20, 2),
                      minimum_available_ram_mib=round(sampler.minimum_ram / 2**20, 2), phase="released")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
