"""Exam-style structured generation and deterministic execution/result grouping."""
import asyncio
import threading

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from pydantic import Field, field_validator, model_validator

from backend.agents.contracts import AgentError, ContractModel, ExecutionContext, Text
from backend.agents.test_gen.prompts import system_prompt, target_prompt
from backend.agents.test_gen.state import ExecutionResult, TestGenInput, TestGenResponse, TestGenerationResult, TestScenario
from backend.config import get_settings
from backend.core import test_context
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import get_logger

logger = get_logger(__name__)


class GeneratedTests(ContractModel):
    scenarios: list[TestScenario] = Field(min_length=3, max_length=12)
    generated_code: Text = Field(max_length=65536, repr=False)

    @field_validator("generated_code")
    @classmethod
    def bound_bytes(cls, value):
        if len(value.encode()) > 65536:
            raise ValueError("Generated code exceeds 64 KiB")
        return value

    @model_validator(mode="after")
    def three_categories(self):
        if {s.category for s in self.scenarios} != {"normal", "boundary", "exception"}:
            raise ValueError("Require normal, boundary and exception scenarios")
        if any(len(s.description) > 2000 or len(s.expected) > 2000 for s in self.scenarios):
            raise ValueError("Scenario text too long")
        return self


def get_test_model():
    from backend.core.llm_factory import get_structured_llm
    return get_structured_llm("test_gen", GeneratedTests)


async def load_target_node(state, runtime: Runtime[ExecutionContext]):
    target = await asyncio.to_thread(test_context.load_target, TestGenInput.model_validate(state["input"]), runtime.context)
    return {"target_source": target}


async def generate_tests_node(state):
    # One structured call combines scenarios and code; no Exam "Think" call or automatic repair.
    model = get_test_model()
    async with asyncio.timeout(get_settings().llm_timeout_seconds):
        raw = await model.ainvoke([SystemMessage(content=system_prompt()),
            HumanMessage(content=target_prompt(state["target_source"], state["input"]["expected_behavior"]))])
    draft = GeneratedTests.model_validate(raw.model_dump() if hasattr(raw, "model_dump") else raw)
    return {"scenarios": [s.model_dump() for s in draft.scenarios], "generated_code": draft.generated_code}


async def validate_tests_node(state, runtime: Runtime[ExecutionContext]):
    error = test_context.validate_tests(state["generated_code"], state["target_source"]["module"])
    artifact = await asyncio.to_thread(test_context.save_artifact, TestGenInput.model_validate(state["input"]),
                                      runtime.context, state["target_source"], state["generated_code"])
    output = {"artifact": artifact, "tests_valid": error is None}
    if error:
        output["execution"] = ExecutionResult(execution_status="syntax_failed", log_summary=error).model_dump()
    return output


async def execute_tests_node(state, runtime: Runtime[ExecutionContext]):
    if runtime.context.use_mcp:
        from backend.mcp.client import call_mcp_tool
        try:
            result = await call_mcp_tool('run_pytest', {'report_id': str(runtime.context.request_id),
                'profile': state['input']['profile']}, context=runtime.context, agent_type='test_gen')
        except DevAgentBaseError as exc:
            logger.error("test_gen.mcp_execution_failed", error_type=type(exc).__name__, error_code=exc.code,
                         error=exc, exc_info=True)
            result = ExecutionResult(execution_status='unverified', log_summary='MCP execution could not be confirmed; inspect the report artifact before resubmitting.')
        return {'execution': result.model_dump(mode='json')}
    from backend.core.test_runner import run_pytest
    cancel = threading.Event()
    job = asyncio.create_task(asyncio.to_thread(run_pytest, runtime.context.request_id,
        context=runtime.context, profile=state["input"]["profile"], cancel=cancel))
    try:
        result = await asyncio.shield(job)
    except asyncio.CancelledError as cancelled:
        cancel.set()
        try:
            await asyncio.shield(job)
        except Exception as exc:
            logger.error("test_gen.cancel_cleanup_failed", error_type=type(exc).__name__, error=exc, exc_info=True)
        raise cancelled
    except DevAgentBaseError as exc:
        logger.error("test_gen.runner_failed", error_type=type(exc).__name__, error_code=exc.code,
                     error=exc, exc_info=True)
        result = ExecutionResult(execution_status="environment_error", log_summary=exc.code + ": runner unavailable or policy denied.")
    return {"execution": result.model_dump(mode="json")}


def aggregate_node(state):
    result = TestGenerationResult(scenarios=state["scenarios"], artifact=state["artifact"], execution=state["execution"])
    execution = result.execution.execution_status
    status = "done" if execution == "passed" else "partial" if execution in ("test_failed", "generated", "unverified") else "failed"
    message = {"passed": "Generated pytest tests passed in the isolated container.",
               "test_failed": "Generated tests executed and detected failures; inspect the bounded log.",
               "unverified": "Execution did not verify any passing tests."}.get(execution, "Test generation/execution could not be verified: " + execution)
    response = TestGenResponse(status=status, content=message, data=result,
        error=AgentError(code="TEST_" + execution.upper(), message=message) if status == "failed" else None)
    return {"result": response.model_dump(mode="json"), "status": status}
