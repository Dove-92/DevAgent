"""Resume's node-local gather, isolated attempts and result aggregation, adapted."""

import asyncio
import json
import unicodedata
from time import perf_counter
from typing import Literal

import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from pydantic import Field, ValidationError

from backend.agents.contracts import AgentError, ContractModel, ExecutionContext
from backend.agents.code_review.prompts import DIMENSION_CATEGORIES, SYSTEM_PROMPT, dimension_prompt
from backend.agents.code_review.state import DIMENSIONS, DimensionResult, Finding, ReviewResponse, ReviewResult, SkippedFile
from backend.config import get_settings
from backend.core.diff_parser import ParsedDiff, build_line_map, parse_unified_diff
from backend.core.exceptions import DevAgentBaseError, InvalidInputError
from backend.core.logger import get_logger

logger = get_logger(__name__)
MAX_CONTEXT_BYTES = 48 * 1024
RETRY_DELAY_SECONDS = 0.2


class ReviewFinding(Finding):
    category: Literal["logic", "boundary", "null_handling", "error_handling", "resource_lifecycle", "data_consistency",
                      "sql_injection", "command_injection", "path_traversal", "unsafe_deserialization", "access_control",
                      "secret_exposure", "readability", "naming", "misleading_comment", "duplication"]


class ReviewFindings(ContractModel):
    findings: list[ReviewFinding] = Field(max_length=5)  # Required: {} is not a successful empty review.


def get_review_model():
    from backend.core.llm_factory import get_structured_llm
    return get_structured_llm("code_review", ReviewFindings)


def parse_diff_node(state: dict) -> dict:
    return {"parsed_diff": parse_unified_diff(state["input"]["patch"]).model_dump(mode="json")}


def load_context_node(state: dict) -> dict:
    parsed = ParsedDiff.model_validate(state["parsed_diff"])
    lines = [f"patch_hash={parsed.patch_hash}", "上下文范围：仅当前Diff，不含完整仓库；列L/R分别为旧/新文件行号。"]
    for file in parsed.files:
        if file.skipped_reason:
            continue
        lines.append(json.dumps({"old_path": file.old_path, "new_path": file.new_path}, ensure_ascii=False))
        for hunk in file.hunks:
            lines.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@")
            for row in hunk.lines:
                lines.append(f"L{row.old_line or '-'} R{row.new_line or '-'} {row.kind}: {row.text}")
    text = "\n".join(lines)
    if len(text.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise InvalidInputError("Numbered review context exceeds 48 KiB; split the diff, no content was truncated.")
    return {"context_blocks": [{"text": text}]}


def _retryable(exc: Exception) -> bool:
    return (isinstance(exc, (TimeoutError, httpx.TransportError, APIConnectionError, APITimeoutError, RateLimitError,
                             ValidationError, OutputParserException))
            or isinstance(exc, APIStatusError) and exc.status_code >= 500
            or isinstance(exc, DevAgentBaseError) and exc.retryable)


def _error(exc: Exception) -> AgentError:
    if isinstance(exc, DevAgentBaseError):
        code = exc.code
    elif isinstance(exc, (TimeoutError, APITimeoutError, httpx.TimeoutException)):
        code = "LLM_TIMEOUT"
    elif isinstance(exc, (ValidationError, OutputParserException)):
        code = "INVALID_MODEL_OUTPUT"
    elif isinstance(exc, APIStatusError) and exc.status_code in (401, 403):
        code = "LLM_AUTH_FAILED"
    else:
        code = "LLM_CALL_FAILED"
    return AgentError(code=code, message="Review dimension could not be completed.", retryable=_retryable(exc))


async def _notify(context: ExecutionContext, dimension: str, status: str) -> bool:
    if context.emit is None:
        return True
    try:
        await context.emit("progress", {"report_id": str(context.request_id), "stage": f"review.{dimension}",
                                        "message": status})
        return True
    except Exception as exc:
        logger.warning("review.observer_failed", error_type=type(exc).__name__)
        return False


async def run_three_dimensions_node(state: dict, runtime: Runtime[ExecutionContext]) -> dict:
    """Each coroutine owns its attempts/result; one writer updates the graph State."""
    parsed = ParsedDiff.model_validate(state["parsed_diff"])
    if not any(file.skipped_reason is None for file in parsed.files):
        return {"dimension_results": [DimensionResult(dimension=d, status="partial", attempts=0,
                                                       elapsed_ms=0).model_dump(mode="json") for d in DIMENSIONS]}
    context_text = state["context_blocks"][0]["text"]
    observer_failures = []
    # Prepare once before fan-out: cold adapter setup belongs to total time, not one dimension.
    try:
        timeout = get_settings().llm_timeout_seconds
        model = get_review_model()
    except Exception as exc:
        return {"dimension_results": [DimensionResult(dimension=d, status="failed", attempts=0,
            error=_error(exc), elapsed_ms=0).model_dump(mode="json") for d in DIMENSIONS]}

    async def review_one_dimension(dimension: str) -> dict:
        started, attempts = perf_counter(), 0
        if not await _notify(runtime.context, dimension, "started"):
            observer_failures.append(dimension)
        messages = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=dimension_prompt(dimension, context_text))]
        for attempt in range(2):
            try:
                attempts = attempt + 1
                async with asyncio.timeout(timeout):
                    output = await model.ainvoke(messages)
                    result = ReviewFindings.model_validate(output.model_dump() if hasattr(output, "model_dump") else output)
                response = DimensionResult(dimension=dimension, status="done", findings=result.findings,
                                           attempts=attempts, elapsed_ms=(perf_counter() - started) * 1000)
                break
            except Exception as exc:
                if attempt == 0 and _retryable(exc):
                    logger.warning("review.dimension_retry", dimension=dimension, error_type=type(exc).__name__)
                    if isinstance(exc, (ValidationError, OutputParserException)):
                        messages.append(HumanMessage(content="上次结构化输出不符合Schema，请按Schema重新输出完整对象；不能用缺字段代替空findings。"))
                    await asyncio.sleep(RETRY_DELAY_SECONDS)
                    continue
                response = DimensionResult(dimension=dimension, status="failed", error=_error(exc), attempts=attempts,
                                           elapsed_ms=(perf_counter() - started) * 1000)
                break
        logger.info("review.dimension_finished", dimension=dimension, status=response.status,
                    attempts=response.attempts, elapsed_ms=round(response.elapsed_ms, 2))
        if not await _notify(runtime.context, dimension, response.status):
            observer_failures.append(dimension)
        return response.model_dump(mode="json")

    results = await asyncio.gather(*(review_one_dimension(d) for d in DIMENSIONS))
    warnings = list(state["warnings"])
    if observer_failures:
        warnings.append("PROGRESS_OBSERVER_FAILED: review results were retained.")
    return {"dimension_results": results, "warnings": warnings}


def _invalid_reference(finding: Finding, parsed: ParsedDiff, mapping: dict, dimension: str) -> str | None:
    if finding.category not in DIMENSION_CATEGORIES[dimension]:
        return "WRONG_REVIEW_DIMENSION"
    if dimension == "style" and finding.severity in ("critical", "high"):
        return "STYLE_SEVERITY_INVALID"
    location = finding.location
    if location.patch_hash != parsed.patch_hash:
        return "PATCH_HASH_MISMATCH"
    if location.end_line - location.start_line + 1 > len(mapping):
        return "INVALID_LINE_RANGE"
    rows = [mapping.get((location.file_path, location.side, n)) for n in range(location.start_line, location.end_line + 1)]
    if not rows or any(row is None for row in rows):
        return "UNKNOWN_DIFF_LOCATION"
    if not any(row.kind == ("add" if location.side == "RIGHT" else "remove") for row in rows):
        return "UNCHANGED_ONLY_LOCATION"
    if finding.evidence not in "\n".join(row.text for row in rows):
        return "EVIDENCE_NOT_IN_RANGE"
    return None


def validate_findings_node(state: dict) -> dict:
    parsed = ParsedDiff.model_validate(state["parsed_diff"])
    mapping = build_line_map(parsed)
    results, warnings = [], list(state["warnings"])
    for raw in state["dimension_results"]:
        dimension = DimensionResult.model_validate(raw)
        valid, invalid = [], []
        for finding in dimension.findings:
            reason = _invalid_reference(finding, parsed, mapping, dimension.dimension)
            if reason:
                invalid.append(reason)
            else:
                valid.append(finding)
        if invalid:
            dimension = dimension.model_copy(update={"status": "partial", "findings": valid,
                "error": AgentError(code="INVALID_FINDING", message="Some findings had unverifiable diff evidence.")})
            warnings.append(f"{dimension.dimension}: discarded {len(invalid)} invalid finding(s): {','.join(sorted(set(invalid)))}")
        results.append(dimension.model_dump(mode="json"))
    return {"dimension_results": results, "warnings": warnings}


def _normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def aggregate_node(state: dict) -> dict:
    parsed = ParsedDiff.model_validate(state["parsed_diff"])
    dimensions = [DimensionResult.model_validate(d) for d in state["dimension_results"]]
    priorities = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    unique = {}
    for dimension in dimensions:
        for finding in dimension.findings:
            location = finding.location
            key = (location.file_path, location.side, location.start_line, location.end_line,
                   _normalized(finding.category).casefold(), _normalized(finding.evidence))
            if key not in unique or priorities[finding.severity] < priorities[unique[key].severity]:
                unique[key] = finding
    findings = sorted(unique.values(), key=lambda f: (priorities[f.severity], f.location.file_path,
                      f.location.side, f.location.start_line, f.category))
    skipped = [SkippedFile(file_path=f.path, reason=f.skipped_reason) for f in parsed.files if f.skipped_reason]
    all_failed = all(d.status == "failed" for d in dimensions)
    status = "failed" if all_failed else "partial" if skipped or any(d.status != "done" for d in dimensions) else "done"
    result = ReviewResult(dimensions=dimensions, findings=findings, files_seen=len(parsed.files),
                          files_reviewed=0 if all_failed else sum(not f.skipped_reason for f in parsed.files),
                          skipped=skipped, elapsed_ms=(perf_counter() - state["started_at"]) * 1000)
    error = None
    if all_failed:
        codes = {d.error.code for d in dimensions}
        error = AgentError(code=next(iter(codes)) if len(codes) == 1 else "REVIEW_FAILED",
                           message="All review dimensions failed.", retryable=any(d.error.retryable for d in dimensions))
    warnings = list(state["warnings"])
    warnings.extend(f"SKIPPED:{f.file_path}:{f.reason}" for f in skipped)
    if all_failed:
        content = "代码审查失败：三个维度均未完成，不能据此判断代码是否存在问题。"
    elif findings:
        parts = [f"代码审查{'部分完成' if status == 'partial' else '完成'}，发现 {len(findings)} 项可定位问题（仅基于Diff）。"]
        for finding in findings:
            loc = finding.location
            parts.append(f"- [{finding.severity}] {loc.file_path}:{loc.start_line}-{loc.end_line} ({loc.side}) {finding.category}\n"
                         f"  条件：{finding.condition}\n  证据：{finding.evidence}\n  建议：{finding.suggestion}")
        content = "\n".join(parts)
    elif status == "done":
        content = "三个维度已完成本次Diff审查，未发现有可靠证据支持的问题；这不保证代码没有缺陷。"
    else:
        content = "代码审查部分完成，当前没有可核实的问题条目；失败维度或未覆盖内容不能视为检查通过。"
    response = ReviewResponse(status=status, content=content, data=result, warnings=warnings, error=error)
    return {"status": status, "result": response.model_dump(mode="json"),
            "error": error.model_dump(mode="json") if error else None, "warnings": warnings}
