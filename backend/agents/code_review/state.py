"""State and per-dimension result contracts for evidence-based review."""

from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, field_validator, model_validator

from backend.agents.contracts import (
    AgentError, AgentResponse, AgentState, ContractModel, Count, DiffSourceRef,
    CommitSHA, Milliseconds, RelativePath, SourceRef, Text,
)

Dimension = Literal["defects", "security", "style"]
DIMENSIONS: tuple[Dimension, ...] = ("defects", "security", "style")


class ReviewInput(ContractModel):
    repo_id: UUID | None = None
    session_id: UUID | None = None
    patch: Text | None = Field(default=None, repr=False)
    context_commit: CommitSHA | None = None
    base: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    head: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None

    @field_validator("patch")
    @classmethod
    def bounded_patch(cls, value):
        if value is not None and len(value.encode("utf-8")) > 256 * 1024:
            raise ValueError("Patch exceeds the 256 KiB limit.")
        return value

    @field_validator("base", "head")
    @classmethod
    def safe_ref_text(cls, value):
        if value is not None and (value.startswith("-") or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError("Invalid revision text.")
        return value

    @model_validator(mode="after")
    def exactly_one_source(self):
        if self.context_commit is not None and (self.patch is None or self.repo_id is None):
            raise ValueError("Source context requires a patch, repository and fixed context_commit.")
        if self.patch is not None:
            if self.base is not None or self.head is not None:
                raise ValueError("Choose patch or base/head, not both.")
        elif self.base is None or self.head is None or self.repo_id is None:
            raise ValueError("Revision review requires repository, base and head.")
        return self


class Finding(ContractModel):
    kind: Literal["defect", "suggestion"] = "defect"  # Historical reports remain readable.
    category: Text
    severity: Literal["critical", "high", "medium", "low"]
    location: DiffSourceRef
    condition: Text
    evidence: Text
    suggestion: Text


class DimensionResult(ContractModel):
    dimension: Dimension
    status: Literal["done", "partial", "failed"]
    findings: list[Finding] = Field(default_factory=list)
    error: AgentError | None = None
    attempts: int = Field(ge=0, le=2, strict=True)
    elapsed_ms: Milliseconds

    @model_validator(mode="after")
    def failure_is_explicit(self):
        if self.status == "failed" and self.error is None:
            raise ValueError("A failed dimension requires an error, never a default score.")
        if self.status == "done" and self.error is not None:
            raise ValueError("A completed dimension cannot contain an error.")
        return self


class SkippedFile(ContractModel):
    file_path: RelativePath
    reason: Text


class ReviewResult(ContractModel):
    dimensions: list[DimensionResult] = Field(min_length=3, max_length=3)
    findings: list[Finding]
    files_seen: Count
    files_reviewed: Count
    skipped: list[SkippedFile] = Field(default_factory=list)
    elapsed_ms: Milliseconds
    context_sources: list[SourceRef] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def complete_dimension_slots(self):
        if {d.dimension for d in self.dimensions} != set(DIMENSIONS):
            raise ValueError("Exactly one result per review dimension is required.")
        if self.files_reviewed > self.files_seen:
            raise ValueError("Reviewed files cannot exceed seen files.")
        return self


class ReviewResponse(AgentResponse[ReviewResult]):
    task_type: Literal["code_review"] = "code_review"

    @model_validator(mode="after")
    def completed_coverage(self):
        if self.data is not None and all(d.status == "failed" for d in self.data.dimensions) and self.status != "failed":
            raise ValueError("All dimensions failed; response cannot claim a completed/partial review.")
        if self.status == "done" and self.data is not None:
            if (any(d.status != "done" for d in self.data.dimensions) or self.data.skipped
                    or self.data.files_reviewed != self.data.files_seen or self.data.files_reviewed == 0):
                raise ValueError("Incomplete review coverage cannot be done.")
        return self


class ReviewState(AgentState):
    parsed_diff: NotRequired[dict[str, JsonValue]]
    context_blocks: NotRequired[list[dict[str, JsonValue]]]
    dimension_results: NotRequired[list[dict[str, JsonValue]]]
    context_sources: NotRequired[list[dict[str, JsonValue]]]
