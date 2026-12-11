"""Scoped hybrid retrieval → original-query rerank → numbered grounded answer."""

import asyncio
import json
import re
from pathlib import Path
from time import perf_counter

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from pydantic import Field

from backend.agents.contracts import ContractModel, ExecutionContext, RelativePath, SourceRef, Text
from backend.agents.repo_qa.prompts import SYSTEM_PROMPT, question_prompt
from backend.agents.repo_qa.evidence import plain_symbols, direct_definitions, local_helpers, definition_matches, evidence_decision, asks_for_definition
from backend.agents.repo_qa.state import QAResult, RepoQAInput, RepoQAResponse, RetrievalMetadata
from backend.config import get_settings
from backend.core.code_loader import verify_chunk
from backend.core.knowledge_base import BGEMEmbedder, KnowledgeBaseClient, MODEL_LOCK
from backend.core.resources import logged_phase
from backend.core.repo_access import GitRepository, source_repository, RepositoryCatalog, allowed_file, failure
from backend.core.reranker import BGEReranker
from backend.core.source_context import assemble_context
from pydantic import TypeAdapter


class AnswerDraft(ContractModel):
    answer: Text
    sufficient: bool
    citation_ids: list[int] = Field(max_length=3)


def get_catalog():
    return RepositoryCatalog(get_settings())


def extract_query_hints(question):
    paths, symbols = [], []
    for hint in re.findall(r"`([^`]{1,200})`", question)[:4]:
        if hint.lower().endswith((".py", ".md")):
            path = TypeAdapter(RelativePath).validate_python(hint)
            if not allowed_file(path):
                raise failure("PATH_DENIED", "The requested source path is excluded from indexing.")
            paths.append(path)
        elif all(part.isidentifier() for part in hint.split(".")):
            symbols.append(hint)
    return list(dict.fromkeys(paths)), list(dict.fromkeys(symbols + plain_symbols(question)))[:4]


def prepare_retrieval(request: RepoQAInput, context: ExecutionContext, tool_sources=()):
    with MODEL_LOCK:
        return _prepare_retrieval_locked(request, context, tool_sources)


def _prepare_retrieval_locked(request: RepoQAInput, context: ExecutionContext, tool_sources=()):
    catalog, kb = get_catalog(), None
    try:
        with catalog.read_locked(request.repo_id, context.user_id) as session:
            from backend.core.dynamic_source import approved_snapshot,direct_qa_context
            metadata=approved_snapshot(session.record,context,request.commit)
            if metadata and (session.record.index_status!='ready' or session.record.indexed_commit!=metadata.fetched_commit):
                paths,symbols=extract_query_hints(request.question)
                return direct_qa_context(request,context,session,catalog,paths,symbols,tool_sources)
            if session.record.index_status != "ready" or not session.record.indexed_commit:
                raise failure("INDEX_NOT_READY", "Index the registered repository before querying.")
            git = source_repository(session.record,catalog.settings,request.commit,legacy_git=GitRepository)
            commit = session.record.indexed_commit
            git.ensure_unchanged(commit)
            started = perf_counter()
            paths, symbols = extract_query_hints(request.question)
            kb = KnowledgeBaseClient()
            kb.score_diagnostics = True
            with logged_phase("bge_load", context.request_id):
                embedder = BGEMEmbedder.get_instance()
            try:
                with logged_phase("query_embedding", context.request_id):
                    dense, sparse = embedder.encode_query(request.question)
                    dense = [float(value) for value in dense]
                    sparse = {int(key): float(value) for key, value in sparse.items()}
            finally:
                embedder = None
            with logged_phase("hybrid_retrieval", context.request_id):
                candidates = kb.hybrid_search(request.repo_id, commit, dense, sparse)
            for path in paths:
                candidates.extend(kb.exact_candidates(request.repo_id, commit, path=path))
            for symbol in symbols:
                candidates.extend(kb.exact_candidates(request.repo_id, commit, symbol=symbol))
            for source in tool_sources:
                if source.repository != request.repo_id or source.commit != commit:
                    raise failure('INDEX_CHANGED', 'MCP hints no longer match the indexed snapshot.')
                candidates.extend(c for c in kb.exact_candidates(request.repo_id, commit, path=source.file_path)
                                  if c.source.symbol == source.symbol)
            candidates = list({c.id: c for c in candidates}.values())
            definitions = direct_definitions(candidates, symbols, paths)
            helpers = []
            for definition in definitions:
                for name in local_helpers(definition):
                    for candidate in kb.exact_candidates(request.repo_id, commit, symbol=name):
                        if (candidate.source.file_path == definition.source.file_path and definition_matches(candidate,name)
                                and candidate.id not in {c.id for c in definitions+helpers}):
                            helpers.append(candidate)
                            if len(helpers) == 2:
                                break
                    if len(helpers) == 2:
                        break
                if len(helpers) == 2:
                    break
            candidates = list({c.id:c for c in definitions+helpers+candidates}.values())[:20]
            files = git.files(commit)
            for chunk in candidates:
                if chunk.source.repository != request.repo_id or chunk.source.commit != commit:
                    raise failure("INVALID_SOURCE", "Retrieval returned another repository/version.")
                verify_chunk(chunk, git, files)
            ranked, score = [], None
            if candidates:
                with logged_phase("reranker_load", context.request_id):
                    reranker = BGEReranker.get_instance()
                try:
                    with logged_phase("reranker_inference", context.request_id):
                        ranked, score = reranker.rerank_with_confidence(request.question, candidates, top_k=5)
                finally:
                    reranker = None
            definition_symbols = symbols if asks_for_definition(request.question) else []
            enough, reason = evidence_decision(ranked,score,catalog.settings.rag_relevance_threshold,definition_symbols,definitions)
            pinned = definitions+helpers if reason == "verified_definition" else []
            context_text, sources, warnings = assemble_context(ranked,pinned=pinned) if enough else ("", [], [])
            from backend.core.logger import get_logger
            get_logger(__name__).info("repo_qa.evidence_decision", reason=reason, sufficient=bool(enough and sources),
                top_score=score, semantic_threshold=catalog.settings.rag_relevance_threshold, symbols=symbols,
                context_sources=[{"file_path":s.file_path,"symbol":s.symbol,"start_line":s.start_line,"end_line":s.end_line} for s in sources])
            git.ensure_unchanged(commit)
            return {"resolved_commit": commit, "ranked_chunks": [{"id": r.chunk.id, "score": r.score,
                    "source": r.chunk.source.model_dump(mode="json")} for r in ranked], "context_text": context_text,
                    "selected_sources": [s.model_dump(mode="json") for s in sources],
                    "evidence_status": "sufficient" if enough and sources else "insufficient",
                    "retrieval_metadata": RetrievalMetadata(commit=commit, candidates=len(candidates), reranked=len(ranked),
                         top_score=score, elapsed_ms=(perf_counter() - started) * 1000).model_dump(mode="json"), "warnings": warnings}
    finally:
        if kb is not None: kb.close()
        catalog.close()


async def retrieve_node(state, runtime: Runtime[ExecutionContext]):
    request = RepoQAInput.model_validate(state['input'])
    from backend.agents.contracts import historical_query
    request = request.model_copy(update={'question': historical_query(request.question, runtime.context)})
    hints = []
    if runtime.context.use_mcp:
        paths, symbols = extract_query_hints(request.question)
        if symbols:
            def fixed_commit():
                catalog = get_catalog()
                try:
                    with catalog.read_locked(request.repo_id, runtime.context.user_id) as session:
                        from backend.core.dynamic_source import approved_snapshot
                        metadata=approved_snapshot(session.record,runtime.context,request.commit)
                        commit = metadata.fetched_commit if metadata else session.record.indexed_commit
                        if not metadata and (session.record.index_status != 'ready' or not commit):
                            raise failure('INDEX_NOT_READY', 'Index the repository first.')
                        source_repository(session.record,catalog.settings,request.commit,legacy_git=GitRepository).ensure_unchanged(commit)
                        return commit
                finally:
                    catalog.close()
            commit = await asyncio.to_thread(fixed_commit)
            from backend.mcp.client import call_mcp_tool
            result = await call_mcp_tool('search_code', {'repo_id': str(request.repo_id), 'commit': commit,
                'query': symbols[0], 'path_prefix': paths[0] if paths else None, 'limit': 3},
                context=runtime.context, agent_type='repo_qa')
            hints = [item.source for item in result.items]
    result = (await asyncio.to_thread(prepare_retrieval, request, runtime.context, hints) if hints
              else await asyncio.to_thread(prepare_retrieval, request, runtime.context))
    if runtime.context.use_mcp:
        from backend.mcp.agent_tools import verify_sources
        await verify_sources(result['selected_sources'], context=runtime.context, agent_type='repo_qa')
    result['warnings']=[*state.get('warnings',[]),*result.get('warnings',[])]
    return result


def validate_citations(draft: AnswerDraft, sources):
    markers = {int(n) for n in re.findall(r"\[来源(\d+)\]", draft.answer)}
    claimed = set(draft.citation_ids)
    if (not markers or markers != claimed or len(claimed) != len(draft.citation_ids)
            or any(n < 1 or n > len(sources) for n in claimed)):
        raise failure("INVALID_CITATION", "Answer contains missing or invalid source references.")
    return [sources[n - 1] for n in sorted(claimed)]


def get_answer_model():
    from backend.core.llm_factory import get_structured_llm
    return get_structured_llm("repo_qa", AnswerDraft)


async def generate_answer_node(state, runtime: Runtime[ExecutionContext] = None):
    from backend.core.retry import is_retryable
    from backend.agents.contracts import historical_messages
    from backend.core.public_knowledge import prepare_public_knowledge, reference_messages
    from backend.core.dynamic_source import scope_messages
    knowledge=await prepare_public_knowledge('repo_qa',state['input']['question'],state['context_text'])
    public_update={'public_knowledge':knowledge,'warnings':[*state.get('warnings',[]),*knowledge['warnings']]}
    messages = [SystemMessage(content=SYSTEM_PROMPT), *scope_messages(state), *reference_messages(knowledge), *historical_messages(runtime.context if runtime else None),
                HumanMessage(content=question_prompt(state["input"]["question"], state["context_text"]))]
    for attempt in range(2):
        try:
            with logged_phase("answer_generation", state.get("request_id", "-")):
                from backend.core.resources import prepare_llm
                model = await prepare_llm(get_answer_model)
                async with asyncio.timeout(get_settings().llm_timeout_seconds):
                    raw = await model.ainvoke(messages)
            draft = AnswerDraft.model_validate(raw.model_dump() if hasattr(raw, "model_dump") else raw)
            if not draft.sufficient:
                return {"evidence_status": "insufficient", "answer_draft": None, **public_update}
            validate_citations(draft, state["selected_sources"])
            return {"answer_draft": draft.model_dump(mode="json"), **public_update}
        except Exception as exc:
            if attempt == 0 and (is_retryable(exc) or getattr(exc, "code", None) == "INVALID_CITATION"):
                messages.append(HumanMessage(content="上次输出不符合结构或引用要求；请严格使用给定来源编号，无法回答就sufficient=false。"))
                await asyncio.sleep(.2)
                continue
            raise


def insufficient_node(state):
    return {"answer_draft": None, "evidence_status": "insufficient"}


def validate_snapshot(request, context, commit):
    catalog = get_catalog()
    try:
        with catalog.read_locked(request.repo_id, context.user_id) as session:
            from backend.core.dynamic_source import approved_snapshot
            metadata=approved_snapshot(session.record,context,commit)
            if metadata:
                if metadata.fetched_commit!=commit:raise failure('INDEX_CHANGED','The registered snapshot changed.')
                source_repository(session.record,catalog.settings,commit,legacy_git=GitRepository).ensure_unchanged(commit)
                return
            if session.record.index_status != "ready" or session.record.indexed_commit != commit:
                raise failure("INDEX_CHANGED", "The index changed during answer generation; retry after indexing.")
            source_repository(session.record,catalog.settings,request.commit,legacy_git=GitRepository).ensure_unchanged(commit)
    finally:
        catalog.close()


async def finish_node(state, runtime: Runtime[ExecutionContext]):
    await asyncio.to_thread(validate_snapshot, RepoQAInput.model_validate(state["input"]), runtime.context, state["resolved_commit"])
    sources = []
    answer = "当前仓库检索证据不足，无法可靠回答；请补充明确的文件、符号或问题范围。"
    if state["evidence_status"] == "sufficient":
        draft = AnswerDraft.model_validate(state["answer_draft"])
        sources = [SourceRef.model_validate(s) for s in validate_citations(draft, state["selected_sources"])]
        # Response.sources contains cited items only. Compact the displayed IDs
        # as well, so citing only context source 2 still resolves to sources[0].
        numbers = {old: new for new, old in enumerate(sorted(draft.citation_ids), 1)}
        answer = re.sub(r"\[来源(\d+)\]", lambda match: f"[来源{numbers[int(match[1])]}]", draft.answer)
    result = QAResult(answer=answer, sources=sources, retrieval=RetrievalMetadata.model_validate(state["retrieval_metadata"]),
                      evidence_status=state["evidence_status"])
    response = RepoQAResponse(status="done" if sources else "partial", content=answer, data=result, warnings=state["warnings"],
        public_knowledge=state.get('public_knowledge',{}).get('references',[]))
    return {"result": response.model_dump(mode="json"), "status": response.status}
