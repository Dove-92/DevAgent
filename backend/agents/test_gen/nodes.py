"""Exam-style structured generation and deterministic execution/result grouping."""
import asyncio
import threading

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from pydantic import Field, field_validator, model_validator

from backend.agents.contracts import AgentError, ContractModel, ExecutionContext, Text, historical_messages, upstream_review_messages
from backend.agents.test_gen.prompts import system_prompt, target_prompt
from backend.agents.test_gen.state import ExecutionResult, TestGenInput, TestGenResponse, TestGenerationResult, TestScenario
from backend.config import get_settings
from backend.core import test_context
from backend.core.exceptions import DevAgentBaseError
from backend.core.logger import get_logger
from backend.core.resources import prepare_llm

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
    historical = runtime.context.upstream_review or runtime.context.historical_context
    if runtime.context.upstream_review:
        from backend.core.repo_access import failure
        for finding in historical.result['findings']:
            location = finding['location']
            lines = target['source'].splitlines()
            current = '\n'.join(lines[location['start_line'] - 1:location['end_line']]).strip()
            if location['file_path'] != target['path'] or finding['evidence'].strip() not in current:
                raise failure('UPSTREAM_SOURCE_MISMATCH', 'Current fixed source does not match upstream finding evidence.')
            if target.get('symbol') and not any(item['name'] == target['symbol']
                    and item['start_line'] <= location['start_line'] <= location['end_line'] <= item['end_line']
                    for item in target['symbols']):
                raise failure('UPSTREAM_TARGET_MISMATCH', 'Requested symbol does not contain the upstream finding.')
    if historical and not target.get('symbol') and historical.reference.task_type == 'code_review':
        findings = historical.result.get('findings') or []
        if historical.reference.finding_index and len(findings) == 1:
            finding = findings[0]
            location = finding['location']
            lines = target['source'].splitlines()
            current = '\n'.join(lines[location['start_line'] - 1:location['end_line']]).strip()
            if (location['file_path'] == target['path'] and location.get('side') == 'RIGHT'
                    and current == finding['evidence'].strip()):
                symbols = [item for item in target['symbols']
                           if item['kind'] in ('FunctionDef', 'AsyncFunctionDef')
                           and item['start_line'] <= location['start_line'] <= location['end_line'] <= item['end_line']]
                if symbols:
                    target = {**target, 'symbol': min(symbols, key=lambda item: item['end_line'] - item['start_line'])['name']}
    return {"target_source": target}


async def generate_tests_node(state, runtime: Runtime[ExecutionContext] = None):
    # One structured call combines scenarios and code; no Exam "Think" call or automatic repair.
    from backend.core.public_knowledge import prepare_public_knowledge, reference_messages
    from backend.core.dynamic_source import scope_messages
    context=runtime.context if runtime else None
    review_reference=(context.upstream_review or context.historical_context) if context else None
    finding_hints=''
    if review_reference and review_reference.reference.task_type=='code_review':
        finding_hints=str(review_reference.result.get('findings',[]))[:4000]
    knowledge=await prepare_public_knowledge('test_gen',state['input']['expected_behavior'],
        finding_hints+'\n'+state['target_source']['source'])
    model = await prepare_llm(get_test_model)
    references = historical_messages(runtime.context if runtime else None)
    references += upstream_review_messages(runtime.context if runtime else None)
    if references:
        references.append(HumanMessage(content='本轮回归只围绕选中历史问题所涉接口，不扩展无关方法。'))
    references.append(HumanMessage(content=(
            f"本轮目标导入模块必须是 {state['target_source']['module']}，按此完整模块名import目标，不能省略src等前缀或使用环境里其他同名包。"
            '每个test_都要直接调用目标函数并验证结果，不能只断言模块常量或只调用测试helper；类方法请用类名.方法(实例, 参数)的显式形式，'
            '使现有静态检查能识别pytest.raises内部的目标调用。不要用helper或实例别名隐藏目标调用。')))
    references += reference_messages(knowledge)
    async with asyncio.timeout(get_settings().llm_timeout_seconds):
        raw = await model.ainvoke([SystemMessage(content=system_prompt()), *scope_messages(state),
            *references,
            HumanMessage(content=target_prompt(state["target_source"], state["input"]["expected_behavior"]))])
    draft = GeneratedTests.model_validate(raw.model_dump() if hasattr(raw, "model_dump") else raw)
    return {"scenarios": [s.model_dump() for s in draft.scenarios], "generated_code": draft.generated_code,
            'public_knowledge':knowledge,'warnings':[*state.get('warnings',[]),*knowledge['warnings']]}


async def validate_tests_node(state, runtime: Runtime[ExecutionContext]):
    error = test_context.validate_tests(state["generated_code"], state["target_source"]["module"],
                                        state["target_source"].get("symbol"))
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
        warnings=state.get('warnings',[]),public_knowledge=state.get('public_knowledge',{}).get('references',[]),
        error=AgentError(code="TEST_" + execution.upper(), message=message) if status == "failed" else None)
    return {"result": response.model_dump(mode="json"), "status": status}
