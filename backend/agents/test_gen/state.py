"""Exam's grouped intermediate/result contract, adapted to real pytest evidence."""

from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, model_validator

from backend.agents.contracts import (
    AgentResponse, AgentState, CommitSHA, ContentHash, ContractModel, Count,
    Milliseconds, RelativePath, Text,
)

ExecutionStatus = Literal["generated", "syntax_failed", "passed", "test_failed", "environment_error", "timeout", "unverified"]


class TestGenInput(ContractModel):
    repo_id: UUID
    session_id: UUID | None = None
    commit: CommitSHA
    path: RelativePath
    symbol: Annotated[Text, StringConstraints(max_length=200)] | None = None
    expected_behavior: Annotated[Text, StringConstraints(max_length=4000)] = Field(repr=False)
    profile: Literal["python311-basic"] = "python311-basic"


class TestScenario(ContractModel):
    category: Literal["normal", "boundary", "exception"]
    description: Text
    expected: Text


class TestArtifact(ContractModel):
    report_id: UUID
    name: Literal["test_generated.py"] = "test_generated.py"
    content_hash: ContentHash


class JUnitCounts(ContractModel):
    passed: Count
    failed: Count
    errors: Count
    skipped: Count


class ExecutionResult(ContractModel):
    execution_status: ExecutionStatus
    exit_code: int | None = Field(default=None, strict=True)
    counts: JUnitCounts | None = None
    elapsed_ms: Milliseconds | None = None
    log_summary: str = ""  # Bounded, sanitized by the future runner before returning.

    @model_validator(mode="after")
    def passed_requires_execution_evidence(self):
        if self.execution_status == "passed":
            if (self.exit_code != 0 or self.counts is None or self.counts.passed < 1
                    or self.counts.failed or self.counts.errors):
                raise ValueError("Passed requires exit 0, real passes and no failures/errors.")
        if self.execution_status == "test_failed":
            if self.exit_code != 1 or self.counts is None or self.counts.failed + self.counts.errors < 1:
                raise ValueError("Test failure requires pytest exit 1 and failure/error counts.")
        if self.execution_status in ("generated", "syntax_failed", "unverified") and self.exit_code is not None:
            raise ValueError("An unexecuted/unverified result cannot claim a process exit code.")
        return self


class TestGenerationResult(ContractModel):
    scenarios: list[TestScenario] = Field(min_length=1)
    artifact: TestArtifact | None = None
    execution: ExecutionResult

    @model_validator(mode="after")
    def generated_has_artifact(self):
        if self.execution.execution_status in ("generated", "passed", "test_failed", "unverified") and self.artifact is None:
            raise ValueError("Generated/executed tests require an artifact reference.")
        return self


class TestGenResponse(AgentResponse[TestGenerationResult]):
    task_type: Literal["test_gen"] = "test_gen"

    @model_validator(mode="after")
    def execution_matches_terminal_status(self):
        if self.data is not None:
            execution = self.data.execution.execution_status
            expected = ("done" if execution == "passed" else "partial" if execution in
                        ("generated", "test_failed", "unverified") else "failed")
            if self.status != expected:
                raise ValueError("Response status must match actual test execution status.")
        return self


class TestGenState(AgentState):
    target_source: NotRequired[dict[str, JsonValue]]
    scenarios: NotRequired[list[dict[str, JsonValue]]]
    generated_code: NotRequired[str]
    artifact: NotRequired[dict[str, JsonValue]]
    execution: NotRequired[dict[str, JsonValue]]
