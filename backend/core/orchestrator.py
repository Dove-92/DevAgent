"""Minimal LangGraph master: explicit/one-shot routing and one fixed workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import lru_cache
from threading import Lock
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from pydantic import Field, JsonValue, StringConstraints, ValidationError, model_validator

from backend.agents.contracts import (
    AgentError, AgentResponse, AgentType, ContractModel, ExecutionContext, TerminalStatus, Text,
)
from backend.core.logger import get_logger, request_id_context
from backend.core.memory import build_thread_id, get_memory_saver, messages_to_remove

logger = get_logger(__name__)

RequestedTask = Literal["auto", "code_review", "repo_qa", "test_gen", "bug_locator", "review_then_test"]
MasterTask = Literal["code_review", "repo_qa", "test_gen", "bug_locator", "review_then_test", "clarify", "general"]
OutcomeKind = Literal["agent", "workflow", "clarification", "general"]
_PLANS: dict[str, list[AgentType]] = {
    "code_review": ["code_review"],
    "repo_qa": ["repo_qa"],
    "test_gen": ["test_gen"],
    "bug_locator": ["bug_locator"],
    "review_then_test": ["code_review", "test_gen"],
}
_GENERAL_MESSAGES = {"你好", "您好", "hello", "hi", "你能做什么", "你可以做什么", "help"}


class OrchestratorRequest(ContractModel):
    session_id: UUID
    task_type: RequestedTask = "auto"
    repo_id: UUID | None = None
    message: Annotated[Text, StringConstraints(max_length=4000)] | None = Field(default=None, repr=False)
    payload: dict[str, JsonValue] = Field(default_factory=dict, repr=False)

    @model_validator(mode="after")
    def auto_needs_message(self):
        if self.task_type == "auto" and self.message is None:
            raise ValueError("Automatic routing requires a message.")
        return self


class RouteDecision(ContractModel):
    task_type: MasterTask
    reason: Annotated[Text, StringConstraints(max_length=300)]
    missing_fields: list[Annotated[str, StringConstraints(min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=8,
    )


class OrchestratorStepResult(ContractModel):
    task_type: AgentType
    status: TerminalStatus
    response: dict[str, JsonValue]

    @model_validator(mode="after")
    def response_matches_step(self):
        if self.response.get("task_type") != self.task_type or self.response.get("status") != self.status:
            raise ValueError("Step metadata must match its validated Agent response.")
        return self


class OrchestratorResponse(ContractModel):
    schema_version: Literal[1] = 1
    task_type: MasterTask
    kind: OutcomeKind
    status: TerminalStatus
    content: Text
    plan: list[AgentType] = Field(default_factory=list, max_length=2)
    steps: list[OrchestratorStepResult] = Field(default_factory=list, max_length=2)
    agent_executed: bool
    route_reason: str = ""
    missing_fields: list[str] = Field(default_factory=list)
    error: AgentError | None = None

    @model_validator(mode="after")
    def terminal_shape(self):
        if self.status == "failed" and self.error is None:
            raise ValueError("A failed orchestration requires a public error.")
        if self.agent_executed != bool(self.steps):
            raise ValueError("agent_executed must match actual step results.")
        if self.kind == "agent" and len(self.plan) != 1:
            raise ValueError("Single-agent results require one planned step.")
        if self.kind == "workflow" and self.plan != ["code_review", "test_gen"]:
            raise ValueError("Only the fixed review_then_test workflow is supported.")
        return self


class OrchestratorState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    request_id: str
    requested_task: RequestedTask
    task_type: MasterTask
    repo_id: str | None
    payload: dict[str, JsonValue]
    plan: list[AgentType]
    step_index: int
    step_results: list[dict[str, JsonValue]]
    route_reason: str
    missing_fields: list[str]
    kind: OutcomeKind
    response_content: str
    halted: bool
    status: Literal["processing", "done", "partial", "failed"]
    result: dict[str, JsonValue] | None
    error: dict[str, JsonValue] | None


_thread_locks: dict[str, asyncio.Lock] = {}
_thread_locks_guard = Lock()


def _thread_lock(thread_id: str) -> asyncio.Lock:
    with _thread_locks_guard:
        return _thread_locks.setdefault(thread_id, asyncio.Lock())


def _intent_model():
    from backend.core.llm_factory import get_structured_llm
    return get_structured_llm("intent", RouteDecision, temperature=0)


def _agent_spec(task_type: AgentType) -> tuple[type[ContractModel], Callable[..., Awaitable[AgentResponse]]]:
    """Lazy imports preserve the original orchestrator's no-eager-agent-loading behavior."""
    if task_type == "code_review":
        from backend.agents.code_review.graph import run_review
        from backend.agents.code_review.state import ReviewInput
        return ReviewInput, run_review
    if task_type == "repo_qa":
        from backend.agents.repo_qa.graph import run_repo_qa
        from backend.agents.repo_qa.state import RepoQAInput
        return RepoQAInput, run_repo_qa
    if task_type == "test_gen":
        from backend.agents.test_gen.graph import run_test_gen
        from backend.agents.test_gen.state import TestGenInput
        return TestGenInput, run_test_gen
    from backend.agents.bug_locator.graph import run_bug_locator
    from backend.agents.bug_locator.state import BugLocatorInput
    return BugLocatorInput, run_bug_locator


def _step_payload(state: OrchestratorState, task_type: AgentType, context: ExecutionContext) -> dict:
    source = state["payload"].get(task_type, {}) if state["task_type"] == "review_then_test" else state["payload"]
    if not isinstance(source, dict):
        raise ValueError(f"{task_type} payload must be an object.")
    payload = dict(source)
    trusted_session = str(context.session_id)
    if payload.get("session_id") not in (None, trusted_session):
        raise ValueError(f"{task_type}.session_id does not match trusted context.")
    payload["session_id"] = trusted_session
    if state["repo_id"] is not None:
        if payload.get("repo_id") not in (None, state["repo_id"]):
            raise ValueError(f"{task_type}.repo_id does not match the orchestration repository.")
        payload["repo_id"] = state["repo_id"]
    message = next((m.content for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None)
    if isinstance(message, str):
        if task_type == "repo_qa":
            payload.setdefault("question", message)
        elif task_type == "bug_locator":
            payload.setdefault("traceback", message)
        elif task_type == "code_review" and message.startswith("diff --git"):
            payload.setdefault("patch", message)
    return payload


def _validation_fields(exc: ValidationError | ValueError, task_type: AgentType) -> list[str]:
    if isinstance(exc, ValidationError):
        fields = [".".join(str(part) for part in item["loc"]) for item in exc.errors()]
        return [f"{task_type}.{field}" for field in fields[:8]]
    return [f"{task_type}.payload"]


async def route_task_node(state: OrchestratorState, runtime: Runtime[ExecutionContext]) -> dict:
    requested = state["requested_task"]
    message = next((m.content for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), "")
    if requested == "auto" and isinstance(message, str) and message.strip().lower().rstrip("！!。?") in _GENERAL_MESSAGES:
        return {"task_type": "general", "kind": "general", "route_reason": "rule_general",
                "response_content": "我可以执行代码审查、代码库问答、pytest测试生成和缺陷定位。",
                "plan": [], "missing_fields": []}

    if requested == "auto":
        try:
            available = sorted(state["payload"].keys())
            decision = await _intent_model().ainvoke([
                SystemMessage(content=("只做研发任务路由。选择code_review、repo_qa、test_gen、bug_locator、"
                                       "review_then_test、clarify或general。不要执行任务，不要输出置信度。")),
                HumanMessage(content=f"请求：{message}\n已提供字段名：{available}"),
            ])
            decision = RouteDecision.model_validate(decision)
        except Exception as exc:
            logger.error("orchestrator.routing_failed", error_type=type(exc).__name__)
            error = AgentError(code="ROUTING_FAILED", message="Task routing failed.")
            return {"task_type": "clarify", "kind": "clarification", "status": "failed",
                    "route_reason": "routing_failed", "error": error.model_dump(mode="json"),
                    "response_content": "无法确定任务类型，请明确选择代码审查、代码库问答、测试生成或缺陷定位。",
                    "plan": [], "missing_fields": [], "halted": True}
        task_type, reason, missing = decision.task_type, decision.reason, decision.missing_fields
    else:
        task_type, reason, missing = requested, "explicit_task", []

    if task_type in ("general", "clarify"):
        content = ("我可以执行代码审查、代码库问答、pytest测试生成和缺陷定位。" if task_type == "general"
                   else "请补充希望执行的研发任务和必要输入。")
        return {"task_type": task_type, "kind": "general" if task_type == "general" else "clarification",
                "route_reason": reason, "response_content": content, "plan": [], "missing_fields": missing}

    plan = _PLANS[task_type]
    invalid = list(missing)
    for step in plan:
        input_type, _ = _agent_spec(step)
        try:
            input_type.model_validate(_step_payload({**state, "task_type": task_type}, step, runtime.context))
        except (ValidationError, ValueError) as exc:
            invalid.extend(_validation_fields(exc, step))
    invalid = list(dict.fromkeys(invalid))[:8]
    if invalid:
        return {"task_type": "clarify", "kind": "clarification", "route_reason": reason,
                "response_content": "需要补充或修正任务输入后才能执行。", "plan": [],
                "missing_fields": invalid}
    return {"task_type": task_type, "kind": "workflow" if len(plan) > 1 else "agent",
            "route_reason": reason, "plan": plan, "missing_fields": []}


async def _execute_step(state: OrchestratorState, runtime: Runtime[ExecutionContext], task_type: AgentType) -> dict:
    input_type, runner = _agent_spec(task_type)
    try:
        if runtime.context.emit:
            await runtime.context.emit('progress', {'agent': task_type, 'stage': 'agent_started'})
        request = input_type.model_validate(_step_payload(state, task_type, runtime.context))
        response = await runner(request, context=runtime.context)
        response = AgentResponse.model_validate(response.model_dump(mode="json"))
        if response.task_type != task_type:
            raise ValueError("Agent returned a mismatched task type.")
    except Exception as exc:
        logger.error("orchestrator.agent_failed", task_type=task_type, error_type=type(exc).__name__)
        response = AgentResponse(
            task_type=task_type, status="failed", content="Agent execution failed.",
            error=AgentError(code="AGENT_EXECUTION_FAILED", message="Agent execution failed."),
        )
    step = OrchestratorStepResult(
        task_type=task_type, status=response.status, response=response.model_dump(mode="json"),
    )
    if runtime.context.emit:
        await runtime.context.emit('progress', {'agent': task_type, 'stage': 'agent_finished', 'status': response.status})
    return {"step_index": state["step_index"] + 1,
            "step_results": [*state["step_results"], step.model_dump(mode="json")],
            "halted": response.status == "failed"}


async def code_review_node(state: OrchestratorState, runtime: Runtime[ExecutionContext]) -> dict:
    return await _execute_step(state, runtime, "code_review")


async def repo_qa_node(state: OrchestratorState, runtime: Runtime[ExecutionContext]) -> dict:
    return await _execute_step(state, runtime, "repo_qa")


async def test_gen_node(state: OrchestratorState, runtime: Runtime[ExecutionContext]) -> dict:
    return await _execute_step(state, runtime, "test_gen")


async def bug_locator_node(state: OrchestratorState, runtime: Runtime[ExecutionContext]) -> dict:
    return await _execute_step(state, runtime, "bug_locator")


def _next_node(state: OrchestratorState) -> str:
    if state["halted"] or state["step_index"] >= len(state["plan"]):
        return "finish"
    return state["plan"][state["step_index"]]


def finish_node(state: OrchestratorState) -> dict:
    steps = [OrchestratorStepResult.model_validate(item) for item in state["step_results"]]
    error = AgentError.model_validate(state["error"]) if state["error"] else None
    if steps:
        statuses = [step.status for step in steps]
        status: TerminalStatus = ("done" if all(value == "done" for value in statuses)
                                  else "failed" if all(value == "failed" for value in statuses) else "partial")
        contents = [str(step.response["content"]) for step in steps if step.response.get("content")]
        content = "\n\n---\n\n".join(contents) or "Workflow completed without report content."
        failed = next((step for step in steps if step.status == "failed"), None)
        if failed is not None:
            error = AgentError.model_validate(failed.response["error"])
    else:
        status = state["status"] if state["status"] != "processing" else ("partial" if state["kind"] == "clarification" else "done")
        content = state["response_content"]
    response = OrchestratorResponse(
        task_type=state["task_type"], kind=state["kind"], status=status, content=content,
        plan=state["plan"], steps=steps, agent_executed=bool(steps), route_reason=state["route_reason"],
        missing_fields=state["missing_fields"], error=error,
    )
    return {"status": response.status, "result": response.model_dump(mode="json"),
            "error": response.error.model_dump(mode="json") if response.error else None,
            "messages": [AIMessage(content=response.content)]}


def trim_history_node(state: OrchestratorState) -> dict:
    removals = messages_to_remove(state["messages"], window_rounds=10)
    return {"messages": removals} if removals else {}


@lru_cache(maxsize=1)
def build_orchestrator_graph():
    from langgraph.graph import END, START, StateGraph
    graph = StateGraph(OrchestratorState, context_schema=ExecutionContext)
    graph.add_node("route_task", route_task_node)
    for name, node in (("code_review", code_review_node), ("repo_qa", repo_qa_node),
                       ("test_gen", test_gen_node), ("bug_locator", bug_locator_node)):
        graph.add_node(name, node)
    graph.add_node("finish", finish_node)
    graph.add_node("trim_history", trim_history_node)
    graph.add_edge(START, "route_task")
    choices = {task: task for task in _PLANS if task != "review_then_test"}
    choices["finish"] = "finish"
    graph.add_conditional_edges("route_task", _next_node, choices)
    for task in ("code_review", "repo_qa", "test_gen", "bug_locator"):
        graph.add_conditional_edges(task, _next_node, choices)
    graph.add_edge("finish", "trim_history")
    graph.add_edge("trim_history", END)
    return graph.compile(checkpointer=get_memory_saver("orchestrator"))


def _resolve_repo_id(request: OrchestratorRequest) -> str | None:
    candidates = [str(request.repo_id)] if request.repo_id else []
    payloads = [request.payload]
    payloads.extend(request.payload[key] for key in ("code_review", "test_gen")
                    if isinstance(request.payload.get(key), dict))
    for payload in payloads:
        if isinstance(payload, dict) and payload.get("repo_id") is not None:
            candidates.append(str(UUID(str(payload["repo_id"]))))
    if len(set(candidates)) > 1:
        raise ValueError("Orchestration payloads must use one repository.")
    return candidates[0] if candidates else None


def _failed_response(task_type: MasterTask, code: str, message: str) -> OrchestratorResponse:
    error = AgentError(code=code, message=message)
    return OrchestratorResponse(task_type=task_type, kind="clarification", status="failed", content=message,
                                plan=[], steps=[], agent_executed=False, error=error)


async def run_orchestrator(request: OrchestratorRequest, *, context: ExecutionContext) -> OrchestratorResponse:
    """Trusted entry point; explicit tasks bypass the intent model."""
    try:
        request = OrchestratorRequest.model_validate(request.model_dump())
        if request.session_id != context.session_id:
            return _failed_response("clarify", "INVALID_INPUT", "Request session does not match trusted context.")
        repo_id = _resolve_repo_id(request)
        task_type: MasterTask = "clarify" if request.task_type == "auto" else request.task_type
        state: OrchestratorState = {
            "messages": [HumanMessage(content=request.message or f"Execute {request.task_type}.")],
            "request_id": str(context.request_id), "requested_task": request.task_type,
            "task_type": task_type, "repo_id": repo_id, "payload": request.payload,
            "plan": [], "step_index": 0, "step_results": [], "route_reason": "",
            "missing_fields": [], "kind": "clarification", "response_content": "",
            "halted": False, "status": "processing", "result": None, "error": None,
        }
        thread_id = build_thread_id(str(context.user_id), str(context.session_id), repo_id)
        config = {"configurable": {"thread_id": thread_id}}
        with request_id_context(str(context.request_id)):
            async with _thread_lock(thread_id):
                output = await build_orchestrator_graph().ainvoke(state, config=config, context=context)
        return OrchestratorResponse.model_validate(output["result"])
    except (ValidationError, ValueError):
        return _failed_response("clarify", "INVALID_INPUT", "Orchestration input is invalid.")
    except Exception as exc:
        logger.error("orchestrator.failed", error_type=type(exc).__name__)
        return _failed_response("clarify", "ORCHESTRATOR_FAILED", "Orchestration failed.")
