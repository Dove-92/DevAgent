"""One-shot Test Gen graph; independent of master routing and other Agents."""

from functools import lru_cache
from pydantic import ValidationError

from backend.agents.contracts import AgentError, ExecutionContext
from backend.agents.test_gen.state import TestGenInput, TestGenResponse, TestGenState
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import get_logger, request_id_context

logger = get_logger(__name__)


class _TestExecutionState(TestGenState):
    tests_valid: bool


@lru_cache(maxsize=1)
def build_test_gen_graph():
    from langgraph.graph import END, START, StateGraph
    from backend.agents.test_gen.nodes import load_target_node, generate_tests_node, validate_tests_node, execute_tests_node, aggregate_node
    graph = StateGraph(_TestExecutionState, context_schema=ExecutionContext)
    for name, node in [("load_target", load_target_node), ("generate_tests", generate_tests_node),
                       ("validate_tests", validate_tests_node), ("execute_tests", execute_tests_node), ("aggregate", aggregate_node)]:
        graph.add_node(name, node)
    graph.add_edge(START, "load_target")
    graph.add_edge("load_target", "generate_tests")
    graph.add_edge("generate_tests", "validate_tests")
    graph.add_conditional_edges("validate_tests", lambda s: s["tests_valid"], {True: "execute_tests", False: "aggregate"})
    graph.add_edge("execute_tests", "aggregate")
    graph.add_edge("aggregate", END)
    return graph.compile(checkpointer=False)


async def run_test_gen(request: TestGenInput, *, context: ExecutionContext) -> TestGenResponse:
    try:
        request = TestGenInput.model_validate(request.model_dump())
        if request.session_id is not None and request.session_id != context.session_id:
            return _failed("INVALID_INPUT", "Request session does not match trusted context.")
        import asyncio
        from backend.core.dynamic_source import agent_snapshot,scope_warnings
        scope=await asyncio.to_thread(agent_snapshot,request,context,'test_gen')
        state = {"input": request.model_dump(mode="json"), "messages": [], "request_id": str(context.request_id),
                 "task_type": "test_gen", "status": "processing", "warnings": scope_warnings(scope), "error": None,
                 "result": None, "tests_valid": False,"repository_scope":scope}
        with request_id_context(str(context.request_id)):
            output = await build_test_gen_graph().ainvoke(state, context=context)
        return TestGenResponse.model_validate(output["result"])
    except DevAgentBaseError as exc:
        with request_id_context(str(context.request_id)):
            logger.error("test_gen.failed", error_type=type(exc).__name__, error_code=exc.code,
                         error=exc, exc_info=True)
        return _failed(exc.code, str(exc) if exc.code in ('REPOSITORY_ASSESSMENT_REQUIRED','GITHUB_COMMIT_MISMATCH','TARGET_UNSUPPORTED') else "Test Gen could not complete; check repository/model/runner configuration.", exc.retryable)
    except (ValidationError, TimeoutError) as exc:
        with request_id_context(str(context.request_id)):
            logger.error("test_gen.failed", error_type=type(exc).__name__,
                         error_code="INVALID_GENERATION_OR_TIMEOUT", error=exc, exc_info=True)
        return _failed("INVALID_GENERATION_OR_TIMEOUT", "Test generation failed validation or timed out; no execution success was claimed.")
    except Exception as exc:
        with request_id_context(str(context.request_id)):
            logger.error("test_gen.failed", error_type=type(exc).__name__, error_code="TEST_GEN_FAILED",
                         error=exc, exc_info=True)
        return _failed("TEST_GEN_FAILED", "Test Gen failed; no unverified success was returned.")


def _failed(code, message, retryable=False):
    return TestGenResponse(status="failed", content=message, error=AgentError(code=code, message=message, retryable=retryable))
