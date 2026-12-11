"""One-shot code review graph with bounded parallel review dimensions."""

from functools import lru_cache
from time import perf_counter

from pydantic import ValidationError

from backend.agents.contracts import AgentError, ExecutionContext
from backend.agents.code_review.state import ReviewInput, ReviewResponse, ReviewState
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import get_logger, request_id_context

logger = get_logger(__name__)


class _ReviewExecutionState(ReviewState):
    started_at: float  # Invocation-local monotonic clock, never in the public response.


@lru_cache(maxsize=1)
def build_review_graph():
    from langgraph.graph import END, START, StateGraph
    from backend.agents.code_review.nodes import (
        aggregate_node, load_review_context_node, parse_diff_node, run_three_dimensions_node, validate_findings_node,
    )

    builder = StateGraph(_ReviewExecutionState, context_schema=ExecutionContext)
    builder.add_node("parse_diff", parse_diff_node)
    builder.add_node("load_context", load_review_context_node)
    builder.add_node("run_three_dimensions", run_three_dimensions_node)
    builder.add_node("validate_findings", validate_findings_node)

    builder.add_node("aggregate", aggregate_node)
    chain = [START, "parse_diff", "load_context", "run_three_dimensions", "validate_findings", "aggregate", END]
    for left, right in zip(chain, chain[1:]):
        builder.add_edge(left, right)
    return builder.compile(checkpointer=False)


async def run_review(request: ReviewInput, *, context: ExecutionContext) -> ReviewResponse:
    try:
        request = ReviewInput.model_validate(request.model_dump())
        if request.session_id is not None and request.session_id != context.session_id:
            return _failed("INVALID_INPUT", "Request session does not match trusted context.")
        if request.patch is None:
            return _failed("REPOSITORY_CONTEXT_UNAVAILABLE", "Revision review requires repository registration and path authorization, which are not implemented yet.")
        import asyncio
        from backend.core.dynamic_source import agent_snapshot,scope_warnings
        scope=await asyncio.to_thread(agent_snapshot,request,context,'code_review')
        if scope and request.context_commit is None:
            request=request.model_copy(update={'context_commit':scope['commit']})
        warnings = ([] if request.context_commit else
                    ["DIFF_ONLY: no repository files were read; conclusions cover supplied diff context only."])
        warnings+=scope_warnings(scope)
        if request.repo_id is not None and request.context_commit is None:
            warnings.append("REPOSITORY_CONTEXT_NOT_LOADED: repo_id was not used to read or verify a repository.")
        state: _ReviewExecutionState = {"messages": [], "request_id": str(context.request_id), "task_type": "code_review",
                             "input": request.model_dump(mode="json"), "status": "processing", "result": None,
                             "warnings": warnings, "error": None, "started_at": perf_counter(),"repository_scope":scope}
        with request_id_context(str(context.request_id)):
            output = await build_review_graph().ainvoke(state, context=context)
        return ReviewResponse.model_validate(output["result"])
    except ValidationError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("review.execution_failed", error=exc, exc_info=True)
        return _failed("INVALID_INPUT", "Review input or output failed validation.")
    except DevAgentBaseError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("review.execution_failed", error=exc, error_code=exc.code, exc_info=True)
        return _failed(exc.code, str(exc) if exc.code in ('REPOSITORY_ASSESSMENT_REQUIRED','GITHUB_COMMIT_MISMATCH') else "Review could not be completed; check input limits and configuration.", exc.retryable)
    except Exception as exc:
        with request_id_context(str(context.request_id)):
            logger.error("review.execution_failed", error=exc, exc_info=True)
        return _failed("REVIEW_FAILED", "Review execution failed.")


def _failed(code: str, message: str, retryable: bool = False) -> ReviewResponse:
    return ReviewResponse(status="failed", content=message, error=AgentError(code=code, message=message, retryable=retryable))
