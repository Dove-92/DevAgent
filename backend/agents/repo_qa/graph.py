"""Repo QA's conditional retrieval/generation flow, independent of the orchestrator."""

from functools import lru_cache
from pydantic import ValidationError

from backend.agents.contracts import AgentError, ExecutionContext
from backend.agents.repo_qa.state import RepoQAInput, RepoQAResponse, RepoQAState
from backend.core.exceptions import DevAgentBaseError


class _QAExecutionState(RepoQAState):
    retrieval_metadata: dict
    selected_sources: list[dict]
    answer_draft: dict | None


@lru_cache(maxsize=1)
def build_repo_qa_graph():
    from langgraph.graph import END, START, StateGraph
    from backend.agents.repo_qa.nodes import retrieve_node, generate_answer_node, insufficient_node, finish_node
    graph = StateGraph(_QAExecutionState, context_schema=ExecutionContext)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("generate_answer", generate_answer_node)
    graph.add_node("insufficient", insufficient_node)
    graph.add_node("validate_result", finish_node)
    graph.add_edge(START, "retrieve")
    graph.add_conditional_edges("retrieve", lambda state: state["evidence_status"],
                                {"sufficient": "generate_answer", "insufficient": "insufficient"})
    graph.add_edge("generate_answer", "validate_result")
    graph.add_edge("insufficient", "validate_result")
    graph.add_edge("validate_result", END)
    return graph.compile(checkpointer=False)


async def run_repo_qa(request: RepoQAInput, *, context: ExecutionContext) -> RepoQAResponse:
    try:
        request = RepoQAInput.model_validate(request.model_dump())
        if request.session_id != context.session_id:
            return _failed("INVALID_INPUT", "Request session does not match trusted context.")
        from backend.core.logger import request_id_context
        import asyncio
        from backend.core.dynamic_source import agent_snapshot,scope_warnings
        scope=await asyncio.to_thread(agent_snapshot,request,context,'repo_qa')
        state = {"input": request.model_dump(mode="json"), "messages": [], "request_id": str(context.request_id),
                 "task_type": "repo_qa", "status": "processing", "result": None, "error": None, "warnings": scope_warnings(scope),
                 "retrieval_metadata": {}, "selected_sources": [], "answer_draft": None,"repository_scope":scope}
        with request_id_context(str(context.request_id)):
            output = await build_repo_qa_graph().ainvoke(state, context=context)
        return RepoQAResponse.model_validate(output["result"])
    except DevAgentBaseError as exc:
        from backend.core.logger import get_logger, request_id_context
        with request_id_context(str(context.request_id)):
            get_logger(__name__).error("repo_qa.failed", error_type=type(exc).__name__,
                error_code=exc.code, error=exc, exc_info=True)
        return _failed(exc.code, str(exc) if exc.code in ('REPOSITORY_ASSESSMENT_REQUIRED','GITHUB_COMMIT_MISMATCH') else "Repository QA could not be completed; check repository/index/model availability.", exc.retryable)
    except ValidationError as exc:
        from backend.core.logger import get_logger, request_id_context
        with request_id_context(str(context.request_id)):
            get_logger(__name__).error("repo_qa.failed", error=exc, exc_info=True)
        return _failed("INVALID_INPUT_OR_OUTPUT", "Input or generated output failed validation.")
    except Exception as exc:
        from backend.core.logger import get_logger, request_id_context
        with request_id_context(str(context.request_id)):
            get_logger(__name__).error("repo_qa.failed", error_type=type(exc).__name__, error=exc, exc_info=True)
        return _failed("REPO_QA_FAILED", "Repository QA failed; no unverified answer was returned.")


def _failed(code, message, retryable=False):
    return RepoQAResponse(status="failed", content=message, error=AgentError(code=code, message=message, retryable=retryable))
