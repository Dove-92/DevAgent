"""EduAgent dense+sparse adapter and scoped Milvus operations; no collection DDL."""

import gc
import hashlib
import json
import math
import os
from pathlib import Path
from uuid import UUID

from backend.agents.contracts import CommitSHA, SourceRef
from backend.config import get_settings
from backend.core.code_loader import CodeChunk
from backend.core.repo_access import failure
from pydantic import TypeAdapter

FIELDS = ["id", "content", "repository", "commit", "file_path", "symbol", "start_line", "end_line", "content_hash"]


from backend.core.bge_runtime import BGEMEmbedder, MODEL_LOCK, offline, inference_device, dtype_compatibility



def scope_filter(repo_id: UUID, commit: str | None = None):
    repo = str(UUID(str(repo_id)))
    result = f"repository == {json.dumps(repo)}"
    if commit is not None:
        TypeAdapter(CommitSHA).validate_python(commit)
        result += f" and commit == {json.dumps(commit)}"
    return result


def chunk_from_row(row) -> CodeChunk:
    source = SourceRef(**{k: row[k] for k in ("repository", "commit", "file_path", "symbol", "start_line", "end_line", "content_hash")})
    content = row["content"]
    if hashlib.sha256(content.encode()).hexdigest() != source.content_hash:
        raise failure("INVALID_SOURCE", "Vector-store content hash mismatch.")
    return CodeChunk(row["id"], content, source)


class KnowledgeBaseClient:
    def __init__(self, settings=None, *, client=None, initialize_torch=True):
        settings = settings or get_settings()
        if settings.milvus_collection != "devagent_code":
            raise failure("MILVUS_TARGET", "Only the independent code collection may be used.")
        self.collection = "devagent_code"
        self.initialize_torch = initialize_torch
        self.score_diagnostics = False
        if client is None:
            if os.name == "nt" and initialize_torch:
                # Verified on this Windows CUDA stack: importing pymilvus first
                # makes torch's c10.dll initialization fail (WinError 1114).
                import torch  # noqa: F401; initialize DLLs before pymilvus, not model weights.
            from pymilvus import MilvusClient
            client = MilvusClient(uri=settings.milvus_uri, timeout=30)
        self.client = client
        try:
            schema = self.client.describe_collection(self.collection)
            fields = {f["name"]: f for f in schema["fields"]}
            if not set(FIELDS + ["embedding", "sparse_embedding"]) <= fields.keys() or int(fields["embedding"]["params"]["dim"]) != 1024:
                raise failure("MILVUS_SCHEMA", "Existing collection does not match the code schema.")
            self.client.load_collection(self.collection, timeout=60)
        except BaseException:
            self.client.close()
            raise

    def delete_repository(self, repo_id):
        return self.client.delete(collection_name=self.collection, filter=scope_filter(repo_id), timeout=30)

    def upsert(self, chunks, dense, sparse):
        if len(chunks) != len(dense) or len(chunks) != len(sparse):
            raise failure("INVALID_EMBEDDING", "Chunk/vector count mismatch.")
        data = [{**c.row(), "embedding": d, "sparse_embedding": s} for c, d, s in zip(chunks, dense, sparse)]
        self.client.upsert(collection_name=self.collection, data=data, timeout=60)

    def count(self, repo_id, commit):
        rows = self.client.query(collection_name=self.collection, filter=scope_filter(repo_id, commit),
                                 output_fields=["count(*)"], consistency_level="Strong", timeout=30)
        return int(rows[0]["count(*)"])

    def flush(self):
        # pymilvus 2.4.9 has no MilvusClient.flush; use its owned connection, no extra alias/service.
        self.client._get_connection().flush([self.collection], timeout=60)

    def hybrid_search(self, repo_id, commit, dense, sparse):
        if os.name == "nt" and self.initialize_torch:
            import torch  # noqa: F401; keep the same DLL order for request construction.
        from pymilvus import AnnSearchRequest, WeightedRanker
        filters = scope_filter(repo_id, commit)
        requests = [AnnSearchRequest(data=[dense], anns_field="embedding", param={"metric_type": "COSINE", "params": {"ef": 64}}, limit=10, expr=filters),
                    AnnSearchRequest(data=[sparse], anns_field="sparse_embedding", param={"metric_type": "IP", "params": {}}, limit=10, expr=filters)]
        fields = FIELDS + (["embedding", "sparse_embedding"] if self.score_diagnostics else [])
        rows = self.client.hybrid_search(collection_name=self.collection, reqs=requests,
            ranker=WeightedRanker(.7, .3), limit=10, output_fields=fields, consistency_level="Strong", timeout=30)[0]
        if self.score_diagnostics:
            from backend.core.logger import get_logger
            scored = []
            query_norm = math.sqrt(sum(v*v for v in dense))
            for row in rows:
                entity = row["entity"]
                vector = [float(v) for v in entity["embedding"]]
                weights = {int(k): float(v) for k,v in entity["sparse_embedding"].items()}
                norm = query_norm * math.sqrt(sum(v*v for v in vector))
                scored.append({"id": str(row["id"]), "file_path": entity["file_path"], "symbol": entity["symbol"],
                    "start_line": entity["start_line"], "end_line": entity["end_line"],
                    "dense_cosine": sum(a*b for a,b in zip(dense,vector))/norm if norm else None,
                    "sparse_ip": sum(value*weights.get(key,0) for key,value in sparse.items()),
                    "hybrid_score": float(row["distance"])})
            get_logger(__name__).info("repo_qa.hybrid_scores", candidates=scored)
        return [chunk_from_row({**row["entity"], "id": row["id"]}) for row in rows]

    def exact_candidates(self, repo_id, commit, *, path=None, symbol=None):
        if (path is None) == (symbol is None):
            return []
        expression = scope_filter(repo_id, commit) + f" and {'file_path' if path is not None else 'symbol'} == {json.dumps(path if path is not None else symbol, ensure_ascii=False)}"
        rows = self.client.query(collection_name=self.collection, filter=expression, output_fields=FIELDS,
                                 limit=10, consistency_level="Strong", timeout=30)
        return [chunk_from_row(row) for row in rows]

    def close(self):
        self.client.close()


def release_models():
    with MODEL_LOCK:
        from backend.core.reranker import BGEReranker
        try:
            embedder, BGEMEmbedder._instance = BGEMEmbedder._instance, None
            if embedder is not None:
                inference, embedder._model = embedder._model, None
                if inference is not None:
                    try:
                        if getattr(inference, "pool", None) is not None:
                            inference.stop_multi_process_pool(inference.pool)
                    finally:
                        # Discard weights; FlagEmbedding's destructor must not copy them to CPU.
                        inference.pool = inference.model = inference.tokenizer = None
        finally:
            try:
                reranker, BGEReranker._instance = BGEReranker._instance, None
                if reranker is not None:
                    cross_encoder, reranker._model = reranker._model, None
                    if cross_encoder is not None:
                        cross_encoder.model = cross_encoder.tokenizer = None
            finally:
                gc.collect()
                import sys
                torch = sys.modules.get("torch")
                if torch is not None and torch.cuda.is_initialized():
                    torch.cuda.empty_cache()


def fit_token_budget(chunks, tokenizer, max_tokens=8192):
    """Split before embedding, retaining original line coordinates and full hashes."""
    from backend.core.code_loader import make_chunk
    fitted = []
    for chunk in chunks:
        if len(tokenizer.encode(chunk.content, add_special_tokens=True)) <= max_tokens:
            fitted.append(chunk)
            continue
        source = chunk.source
        lines = chunk.content.split("\n")
        if len(lines) > 1:
            half = len(lines) // 2
            pieces = [("\n".join(lines[:half]), source.start_line, source.start_line + half - 1),
                      ("\n".join(lines[half:]), source.start_line + half, source.end_line)]
        else:
            if len(chunk.content) <= 1:
                raise failure("TOKEN_LIMIT", "A single character exceeds the configured token budget.")
            half = len(chunk.content) // 2
            pieces = [(chunk.content[:half], source.start_line, source.end_line),
                      (chunk.content[half:], source.start_line, source.end_line)]
        parts = [make_chunk(source.repository, source.commit, source.file_path, source.symbol or "", start, end, value)
                 for value, start, end in pieces if value.strip()]
        fitted.extend(fit_token_budget(parts, tokenizer, max_tokens))
    return fitted


def index_repository(repo_id, owner_id, catalog, kb, embedder=None):
    from backend.core.code_loader import load_repository
    from backend.core.repo_access import GitRepository, RepositoryError
    with catalog.locked(repo_id, owner_id) as session:
        try:
            git = GitRepository(Path(session.record.root_path), catalog.settings.repo_allowed_roots)
            commit = git.clean_head()
            session.set_status("indexing")
            chunks, summary = load_repository(repo_id, git, commit)
            embedder = embedder or BGEMEmbedder.get_instance()
            chunks = list({c.id: c for c in fit_token_budget(chunks, embedder.tokenizer)}.values())
            if len(chunks) > 2000:
                raise failure("INDEX_LIMIT", "Token splitting exceeds the 2000 chunk limit.")
            git.ensure_unchanged(commit)
            kb.delete_repository(repo_id)
            for start in range(0, len(chunks), 2):
                batch = chunks[start:start + 2]
                dense, sparse = embedder.encode([c.content for c in batch])
                kb.upsert(batch, dense, sparse)
            kb.flush()
            if kb.count(repo_id, commit) != len(chunks):
                raise failure("INDEX_COUNT_MISMATCH", "Committed chunk count differs from the indexed count.")
            git.ensure_unchanged(commit)
            session.set_status("ready", commit)
            return {**summary, "chunks": len(chunks), "repository": str(repo_id), "commit": commit, "status": "ready"}
        except BaseException as exc:
            code = exc.code if isinstance(exc, RepositoryError) else "INDEX_FAILED"
            session.set_status("failed", error=code)
            raise
