"""Conditional report flow for traceback-based diagnosis."""

from functools import lru_cache
from pydantic import ValidationError

from backend.agents.contracts import AgentError, ExecutionContext
from backend.agents.bug_locator.state import BugLocatorInput, BugLocatorResponse, BugLocatorState
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import get_logger, request_id_context

logger = get_logger(__name__)


class _BugExecutionState(BugLocatorState):
    parsed_trace: dict
    commit_source: str
    head_snapshot: str
    limitations: list[str]
    evidence_status: str
    selected_sources: list[dict]
    context_text: str
    retrieval: dict
    index_checked: bool


@lru_cache(maxsize=1)
def build_bug_locator_graph():
    from langgraph.graph import END, START, StateGraph
    from backend.agents.bug_locator.nodes import parse_node, load_context_node, analyze_causes_node, insufficient_node, finish_node
    graph = StateGraph(_BugExecutionState, context_schema=ExecutionContext)
    for name, node in [("parse_traceback", parse_node), ("load_context", load_context_node),
                       ("analyze_causes", analyze_causes_node), ("insufficient", insufficient_node), ("validate_report", finish_node)]:
        graph.add_node(name, node)
    graph.add_edge(START, "parse_traceback")
    graph.add_edge("parse_traceback", "load_context")
    graph.add_conditional_edges("load_context", lambda s: s["evidence_status"], {"sufficient": "analyze_causes", "insufficient": "insufficient"})
    graph.add_edge("analyze_causes", "validate_report")
    graph.add_edge("insufficient", "validate_report")
    graph.add_edge("validate_report", END)
    return graph.compile(checkpointer=False)


async def run_bug_locator(request: BugLocatorInput, *, context: ExecutionContext) -> BugLocatorResponse:
    try:
        request = BugLocatorInput.model_validate(request.model_dump())
        if request.session_id is not None and request.session_id != context.session_id:
            return _failed("INVALID_INPUT", "Request session does not match trusted context.")
        import asyncio
        from backend.core.dynamic_source import agent_snapshot,scope_warnings
        scope=await asyncio.to_thread(agent_snapshot,request,context,'bug_locator')
        state = {"input": request.model_dump(mode="json"), "messages": [], "request_id": str(context.request_id),
                 "task_type": "bug_locator", "status": "processing", "warnings": scope_warnings(scope), "result": None, "error": None,"repository_scope":scope}
        with request_id_context(str(context.request_id)):
            output = await build_bug_locator_graph().ainvoke(state, context=context)
        return BugLocatorResponse.model_validate(output["result"])
    except DevAgentBaseError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("bug_locator.failed", error_type=type(exc).__name__, error_code=exc.code,
                         error=exc, exc_info=True)
        return _failed(exc.code, str(exc) if exc.code in ('REPOSITORY_ASSESSMENT_REQUIRED','GITHUB_COMMIT_MISMATCH') else "Bug diagnosis failed; check repository/index/model availability.", exc.retryable)
    except ValidationError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("bug_locator.failed", error_type=type(exc).__name__, error_code="INVALID_INPUT_OR_OUTPUT",
                         error=exc, exc_info=True)
        return _failed("INVALID_INPUT_OR_OUTPUT", "Diagnostic input/output failed validation.")
    except TimeoutError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("bug_locator.failed", error_type=type(exc).__name__, error_code="MODEL_TIMEOUT",
                         error=exc, exc_info=True)
        return _failed("MODEL_TIMEOUT", "Diagnostic model timed out; no cause was accepted.", True)
    except Exception as exc:
        with request_id_context(str(context.request_id)):
            logger.error("bug_locator.failed", error_type=type(exc).__name__, error_code="BUG_LOCATOR_FAILED",
                         error=exc, exc_info=True)
        return _failed("BUG_LOCATOR_FAILED", "Diagnosis failed; no unverified cause was returned.")


def _failed(code, message, retryable=False):
    return BugLocatorResponse(status="failed", content=message, error=AgentError(code=code, message=message, retryable=retryable))
