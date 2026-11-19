"""One-shot review graph, adapted from Resume's linear graph and node-local gather."""

from functools import lru_cache
from time import perf_counter

from pydantic import ValidationError

from backend.agents.contracts import AgentError, ExecutionContext
from backend.agents.code_review.state import ReviewInput, ReviewResponse, ReviewState
from backend.core.exceptions import DevAgentBaseError


class _ReviewExecutionState(ReviewState):
    started_at: float  # Invocation-local monotonic clock, never in the public response.


@lru_cache(maxsize=1)
def build_review_graph():
    from langgraph.graph import END, START, StateGraph
    from backend.agents.code_review.nodes import (
        aggregate_node, load_context_node, parse_diff_node, run_three_dimensions_node, validate_findings_node,
    )

    builder = StateGraph(_ReviewExecutionState, context_schema=ExecutionContext)
    builder.add_node("parse_diff", parse_diff_node)
    builder.add_node("load_context", load_context_node)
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
        warnings = ["DIFF_ONLY: no repository files were read; conclusions cover supplied diff context only."]
        if request.repo_id is not None:
            warnings.append("REPOSITORY_CONTEXT_NOT_LOADED: repo_id was not used to read or verify a repository.")
        state: _ReviewExecutionState = {"messages": [], "request_id": str(context.request_id), "task_type": "code_review",
                             "input": request.model_dump(mode="json"), "status": "processing", "result": None,
                             "warnings": warnings, "error": None, "started_at": perf_counter()}
        from backend.core.logger import request_id_context
        with request_id_context(str(context.request_id)):
            output = await build_review_graph().ainvoke(state, context=context)
        return ReviewResponse.model_validate(output["result"])
    except ValidationError:
        return _failed("INVALID_INPUT", "Review input or output failed validation.")
    except DevAgentBaseError as exc:
        return _failed(exc.code, "Review could not be completed; check input limits and configuration.", exc.retryable)
    except Exception as exc:
        from backend.core.logger import get_logger
        get_logger(__name__).error("review.execution_failed", error_type=type(exc).__name__)
        return _failed("REVIEW_FAILED", "Review execution failed.")


def _failed(code: str, message: str, retryable: bool = False) -> ReviewResponse:
    return ReviewResponse(status="failed", content=message, error=AgentError(code=code, message=message, retryable=retryable))
