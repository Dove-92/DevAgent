"""Interview's context/report grouping, adapted to traceback and source evidence."""

from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, field_validator, model_validator

from backend.agents.contracts import (
    AgentResponse, AgentState, CommitSHA, ContractModel, Count, SourceRef, Text,
)


class BugLocatorInput(ContractModel):
    repo_id: UUID
    session_id: UUID | None = None
    traceback: Text = Field(repr=False)
    commit: CommitSHA | None = None

    @field_validator("traceback")
    @classmethod
    def bounded_traceback(cls, value):
        if len(value.encode("utf-8")) > 64 * 1024:
            raise ValueError("Traceback exceeds the 64 KiB limit.")
        return value


class ExceptionInfo(ContractModel):
    type: Annotated[Text, StringConstraints(max_length=200)]
    message: str  # Sanitized by the future parser; never echo full raw logs by default.


class TracebackFrame(ContractModel):
    index: Count
    function: str
    line: int = Field(ge=1, strict=True)
    source: SourceRef | None = None  # External/ambiguous frames stay unresolved.


class CauseCandidate(ContractModel):
    location: SourceRef
    evidence_refs: list[SourceRef] = Field(min_length=1)
    reason: Text
    suggested_fix: Text
    uncertainty: Text


class BugReport(ContractModel):
    commit: CommitSHA
    commit_source: Literal["provided", "head"]
    exception: ExceptionInfo
    frames: list[TracebackFrame]
    candidates: list[CauseCandidate]
    evidence_status: Literal["sufficient", "insufficient"]
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def candidates_have_versioned_evidence(self):
        if self.evidence_status == "sufficient" and not self.candidates:
            raise ValueError("Sufficient evidence requires cause candidates.")
        sources = [f.source for f in self.frames if f.source is not None]
        for candidate in self.candidates:
            sources.extend([candidate.location, *candidate.evidence_refs])
        if any(s.commit != self.commit for s in sources):
            raise ValueError("Bug evidence must match the analyzed commit.")
        return self


class BugLocatorResponse(AgentResponse[BugReport]):
    task_type: Literal["bug_locator"] = "bug_locator"

    @model_validator(mode="after")
    def insufficient_is_partial(self):
        if self.status == "done" and self.data is not None and self.data.evidence_status != "sufficient":
            raise ValueError("Insufficient evidence cannot be done.")
        return self


class BugLocatorState(AgentState):
    resolved_commit: NotRequired[str]
    parsed_exception: NotRequired[dict[str, JsonValue]]
    frames: NotRequired[list[dict[str, JsonValue]]]
    context_blocks: NotRequired[list[dict[str, JsonValue]]]
    candidates: NotRequired[list[dict[str, JsonValue]]]
