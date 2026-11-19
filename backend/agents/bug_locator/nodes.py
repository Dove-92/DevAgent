"""Trace evidence first, existing code RAG for supporting context, ID-only diagnosis."""
import asyncio
import time
from pathlib import Path
from typing import Annotated

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from pydantic import Field, model_validator

from backend.agents.contracts import AgentError, ContractModel, ExecutionContext, SourceRef, Text
from backend.agents.bug_locator.prompts import SYSTEM_PROMPT, diagnosis_prompt
from backend.agents.bug_locator.state import BugLocatorInput, BugLocatorResponse, BugReport, CauseCandidate
from backend.config import get_settings
from backend.core.code_loader import chunk_source, verify_chunk
from backend.core.knowledge_base import BGEMEmbedder, KnowledgeBaseClient, MODEL_LOCK
from backend.core.logger import register_secrets
from backend.core.repo_access import GitRepository, RepositoryCatalog, failure
from backend.core.reranker import BGEReranker, RankedDocument
from backend.core.source_context import assemble_context
from backend.core.traceback_parser import parse_traceback, resolve_frame_path, sanitize_text


class DraftCause(ContractModel):
    location_id: int = Field(ge=1, le=3, strict=True)
    evidence_ids: list[Annotated[int, Field(ge=1, le=3, strict=True)]] = Field(min_length=1, max_length=3)
    reason: Text = Field(max_length=3000)
    suggested_fix: Text = Field(max_length=3000)
    uncertainty: Text = Field(max_length=2000)


class DiagnosisDraft(ContractModel):
    sufficient: bool
    candidates: list[DraftCause] = Field(max_length=3)
    limitations: list[str] = Field(max_length=8)

    @model_validator(mode="after")
    def evidence_consistency(self):
        if self.sufficient != bool(self.candidates) or any(len(s) > 1000 for s in self.limitations):
            raise ValueError("Sufficient requires candidates; insufficient requires none; limitations must be bounded")
        return self


def get_catalog():
    return RepositoryCatalog(get_settings())


async def parse_node(state):
    register_secrets(get_settings())
    parsed = parse_traceback(state["input"]["traceback"])
    return {"parsed_trace": parsed, "parsed_exception": parsed["exception"]}


def prepare_context(request, context, parsed):
    catalog, kb = get_catalog(), None
    try:
        with catalog.locked(request.repo_id, context.user_id) as session:
            git = GitRepository(Path(session.record.root_path), catalog.settings.repo_allowed_roots)
            head = git.clean_head()
            commit = request.commit or head
            limits = list(parsed["limitations"])
            if request.commit is None:
                limits.append("COMMIT_FROM_HEAD: current HEAD is assumed, not proven to be the incident version.")
            frames = [{"index": f["index"], "function": f["function"], "line": f["line"], "source": None} for f in parsed["frames"]]
            result = {"resolved_commit": commit, "commit_source": "provided" if request.commit else "head", "head_snapshot": head,
                      "frames": frames, "limitations": limits, "evidence_status": "insufficient", "selected_sources": [],
                      "context_text": "", "context_blocks": [], "retrieval": {}, "index_checked": False}
            if not parsed["supported"]:
                return result
            try:
                files = git.files(commit)
            except Exception as exc:
                if request.commit and request.commit != head and getattr(exc, "code", None) == "GIT_UNAVAILABLE":
                    limits.append("COMMIT_UNAVAILABLE: supplied commit cannot be read; no version was guessed.")
                    return result
                raise
            direct, source_cache, source_bytes = [], {}, 0
            for frame in reversed(parsed["frames"]):
                path = resolve_frame_path(frame["path"], git.root, files)
                if path is None:
                    limits.append("UNRESOLVED_FRAME: external, excluded, ambiguous or unmatched path; no host file was read.")
                    continue
                if path not in source_cache:
                    if len(source_cache) >= 10:
                        limits.append("FRAME_SOURCE_LIMIT: at most 10 source files are resolved.")
                        continue
                    source = git.read_blob(files[path])
                    source_bytes += len(source.encode())
                    if source_bytes > 2 * 1024 * 1024:
                        limits.append("FRAME_SOURCE_LIMIT: frame context exceeds 2 MiB.")
                        continue
                    source_cache[path] = source
                source = source_cache[path]
                lines = source.split("\n")
                if frame["line"] > len(lines) or (frame["code_line"] and frame["code_line"] != lines[frame["line"] - 1].strip()):
                    limits.append("FRAME_VERSION_MISMATCH: line number or displayed source differs from the fixed commit.")
                    continue
                chunks, fallback = chunk_source(request.repo_id, commit, path, source)
                matches = [c for c in chunks if c.source.start_line <= frame["line"] <= c.source.end_line
                           and (fallback or frame["function"].startswith("<") or c.source.symbol.split(".")[-1] == frame["function"])]
                if not matches:
                    limits.append("FRAME_SYMBOL_MISMATCH: function/line cannot be verified in this commit.")
                    continue
                if fallback:
                    limits.append("SOURCE_PARSE_FALLBACK: source syntax requires line-window evidence.")
                chunk = min(matches, key=lambda c: (c.source.end_line - c.source.start_line, c.id))
                verify_chunk(chunk, git, files)
                frames[frame["index"]]["source"] = chunk.source.model_dump(mode="json")
                direct.append(chunk)
            direct = list({c.id: c for c in direct}.values())
            if parsed["frames"] and not direct:
                limits.append("NO_MATCHING_FRAME: semantic similarity cannot override unresolved stack evidence.")
                return result
            if session.record.index_status != "ready" or session.record.indexed_commit != commit:
                limits.append("INDEX_NOT_READY_OR_VERSION_MISMATCH: use an existing index for the analyzed commit; no automatic reindex.")
                return result
            result["index_checked"] = True
            kb = KnowledgeBaseClient()
            query = f"{parsed['exception']['type']} {parsed['exception']['message']} " + " ".join(f["function"] for f in parsed["frames"][-2:])
            with MODEL_LOCK:
                # EduAgent-style process singletons; serialize use without unloading between calls.
                embedder = None
                phase_started = time.perf_counter()
                try:
                    embedder = BGEMEmbedder.get_instance()
                    tokens = embedder.tokenizer.encode(query, add_special_tokens=False)
                    if len(tokens) > 160:
                        query = embedder.tokenizer.decode(tokens[:160], skip_special_tokens=True)
                        limits.append("SEARCH_QUERY_BOUNDED: retrieval keywords were token-bounded; full safe exception remains in the prompt.")
                    dense, sparse = embedder.encode_query(query)
                finally:
                    embedder = None
                embedding_seconds = time.perf_counter() - phase_started
                phase_started = time.perf_counter()
                candidates = kb.hybrid_search(request.repo_id, commit, dense, sparse)
                for path in list(dict.fromkeys(c.source.file_path for c in direct))[:2]:
                    candidates.extend(kb.exact_candidates(request.repo_id, commit, path=path))
                candidates = list({c.id: c for c in candidates}.values())[:12]
                for chunk in candidates:
                    if chunk.source.repository != request.repo_id or chunk.source.commit != commit:
                        raise failure("INVALID_SOURCE", "Retrieval returned another repository/version.")
                    verify_chunk(chunk, git, files)
                search_seconds = time.perf_counter() - phase_started
                reranker = None
                phase_started = time.perf_counter()
                try:
                    reranker = BGEReranker.get_instance() if candidates else None
                    ranked, score = reranker.rerank_with_confidence(query, candidates, top_k=5, batch_size=1) if candidates else ([], None)
                finally:
                    reranker = None
                rerank_seconds = time.perf_counter() - phase_started
            result["retrieval"] = {"candidates": len(candidates), "reranked": len(ranked), "top_score": score,
                                   "direct_frames": len(direct), "query_bounded": len(tokens) > 160,
                                   "embedding_seconds": round(embedding_seconds, 3), "search_seconds": round(search_seconds, 3),
                                   "rerank_seconds": round(rerank_seconds, 3)}
            if not direct and (not ranked or score < catalog.settings.rag_relevance_threshold):
                limits.append("LOW_RETRIEVAL_EVIDENCE: log-only retrieval has no sufficiently relevant code.")
                return result
            if not direct:
                limits.append("NO_VERIFIED_STACK: retrieval locations are hypotheses, not confirmed runtime frames.")
            # A verified frame is deterministic evidence, not an invented reranker confidence.
            return pack_context(result,direct,ranked)
    finally:
        try:
            if kb is not None:
                kb.close()
        finally:
            catalog.close()


async def load_context_node(state, runtime: Runtime[ExecutionContext]):
    result = await asyncio.to_thread(prepare_context, BugLocatorInput.model_validate(state["input"]),
                                     runtime.context, state["parsed_trace"])
    if runtime.context.use_mcp:
        from backend.mcp.agent_tools import verify_sources
        await verify_sources(result['selected_sources'], context=runtime.context, agent_type='bug_locator')
    return result


def pack_context(result,direct,ranked):
    ordered=[RankedDocument(c,0.0,False) for c in direct[:2]]+ranked
    selected,seen=[],set()
    for item in ordered:
        if item.chunk.id not in seen:
            selected.append(item);seen.add(item.chunk.id)
    text,sources,warnings=assemble_context(selected)
    if not any(s.file_path.endswith('.py') for s in sources):
        result['limitations'].append('NO_CODE_CONTEXT: retrieved documents do not establish a code location.')
        return result
    result.update(context_text=text,selected_sources=[s.model_dump(mode='json') for s in sources],
        context_blocks=[{'id':r.chunk.id,'source':r.chunk.source.model_dump(mode='json')} for r in selected[:3]],
        evidence_status='sufficient')
    result['limitations'].extend(warnings)
    return result


def get_diagnosis_model():
    from backend.core.llm_factory import get_structured_llm
    return get_structured_llm("bug_locator", DiagnosisDraft)


def validate_diagnosis(draft, sources, repo_id, commit, frame_sources=()):
    result, seen = [], set()
    canonical = [SourceRef.model_validate(s) for s in sources]
    frame_keys = {SourceRef.model_validate(s).model_dump_json() for s in frame_sources}
    for item in draft.candidates:
        ids = item.evidence_ids
        if (len(set(ids)) != len(ids) or any(type(n) is not int or n < 1 or n > len(canonical) for n in [item.location_id, *ids])
                or item.location_id not in ids):
            raise failure("INVALID_CITATION", "Candidate references do not match verified evidence.")
        location, evidence = canonical[item.location_id - 1], [canonical[n - 1] for n in ids]
        if not location.file_path.endswith(".py") or any(s.repository != repo_id or s.commit != commit for s in [location, *evidence]):
            raise failure("INVALID_CITATION", "Candidate must use code evidence in the analyzed repository/commit.")
        if frame_keys and not any(s.model_dump_json() in frame_keys for s in evidence):
            raise failure("INVALID_CITATION", "Candidate must include a verified runtime-frame source.")
        key = (item.location_id, item.reason)
        if key not in seen:
            seen.add(key)
            result.append(CauseCandidate(location=location, evidence_refs=evidence, reason=sanitize_text(item.reason, 3000),
                suggested_fix=sanitize_text(item.suggested_fix, 3000), uncertainty=sanitize_text(item.uncertainty, 2000)).model_dump(mode="json"))
    return result


async def analyze_causes_node(state):
    from backend.core.retry import is_retryable
    messages = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=diagnosis_prompt(state["parsed_exception"],
        state["parsed_trace"]["exceptions"], state["frames"], state["context_text"], state["limitations"]))]
    for attempt in range(2):
        try:
            async with asyncio.timeout(get_settings().llm_timeout_seconds):
                raw = await get_diagnosis_model().ainvoke(messages)
            draft = DiagnosisDraft.model_validate(raw.model_dump() if hasattr(raw, "model_dump") else raw)
            candidates = validate_diagnosis(draft, state["selected_sources"], BugLocatorInput.model_validate(state["input"]).repo_id,
                state["resolved_commit"], [f["source"] for f in state["frames"] if f["source"]])
            return {"candidates": candidates, "evidence_status": "sufficient" if draft.sufficient else "insufficient",
                    "limitations": state["limitations"] + [sanitize_text(s) for s in draft.limitations]}
        except Exception as exc:
            if attempt == 0 and (is_retryable(exc) or getattr(exc, "code", None) == "INVALID_CITATION"):
                messages.append(HumanMessage(content="输出或引用未通过校验。只用给定来源编号，location_id须在evidence_ids内；证据不足则sufficient=false。"))
                await asyncio.sleep(.2)
                continue
            raise


def insufficient_node(state):
    return {"candidates": [], "evidence_status": "insufficient"}


def validate_snapshot(state, context):
    catalog = get_catalog()
    try:
        request = BugLocatorInput.model_validate(state["input"])
        with catalog.locked(request.repo_id, context.user_id) as session:
            git = GitRepository(Path(session.record.root_path), catalog.settings.repo_allowed_roots)
            head = git.clean_head()
            if state["commit_source"] == "head" and head != state["head_snapshot"]:
                raise failure("REPOSITORY_CHANGED", "HEAD changed during diagnosis.")
            if state["index_checked"]:
                if session.record.index_status != "ready" or session.record.indexed_commit != state["resolved_commit"]:
                    raise failure("INDEX_CHANGED", "Index changed during diagnosis.")
                git.files(state["resolved_commit"])
    finally:
        catalog.close()


async def finish_node(state, runtime: Runtime[ExecutionContext]):
    await asyncio.to_thread(validate_snapshot, state, runtime.context)
    limits = list(dict.fromkeys(state["limitations"]))
    report = BugReport(commit=state["resolved_commit"], commit_source=state["commit_source"], exception=state["parsed_exception"],
        frames=state["frames"], candidates=state.get("candidates", []), evidence_status=state["evidence_status"], limitations=limits)
    content = "当前证据不足，无法给出有代码依据的故障候选；请核对异常、仓库路径与对应版本索引。"
    if report.candidates:
        content = "候选原因（尚需运行数据验证）：\n" + "\n".join(
            f"{n}. {c.location.file_path}:L{c.location.start_line}-L{c.location.end_line} {c.location.symbol or ''}：{c.reason}；建议：{c.suggested_fix}；不确定性：{c.uncertainty}"
            for n, c in enumerate(report.candidates, 1))
    response = BugLocatorResponse(status="done" if report.evidence_status == "sufficient" else "partial", content=content, data=report)
    return {"result": response.model_dump(mode="json"), "status": response.status}
