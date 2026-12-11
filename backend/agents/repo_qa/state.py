"""Request, retrieval evidence, and answer state for repository QA."""

from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, model_validator

from backend.agents.contracts import (
    AgentResponse, AgentState, CommitSHA, ContractModel, Count, Milliseconds, SourceRef, Text,
)


class RepoQAInput(ContractModel):
    repo_id: UUID
    session_id: UUID
    commit: CommitSHA | None = None
    question: Annotated[Text, StringConstraints(max_length=4000)] = Field(repr=False)


class RetrievalMetadata(ContractModel):
    commit: CommitSHA
    candidates: Count
    reranked: Count
    top_score: float | None = Field(default=None, allow_inf_nan=False)
    elapsed_ms: Milliseconds


class QAResult(ContractModel):
    answer: Text
    sources: list[SourceRef]
    retrieval: RetrievalMetadata
    evidence_status: Literal["sufficient", "insufficient"]

    @model_validator(mode="after")
    def evidence_has_sources(self):
        if self.evidence_status == "sufficient" and not self.sources:
            raise ValueError("Sufficient evidence requires sources.")
        if any(s.commit != self.retrieval.commit for s in self.sources):
            raise ValueError("Sources must match the retrieved commit.")
        return self


class RepoQAResponse(AgentResponse[QAResult]):
    task_type: Literal["repo_qa"] = "repo_qa"

    @model_validator(mode="after")
    def insufficient_is_partial(self):
        if self.status == "done" and self.data is not None and self.data.evidence_status != "sufficient":
            raise ValueError("Insufficient evidence cannot be done.")
        return self


class RepoQAState(AgentState):
    resolved_commit: NotRequired[str]
    ranked_chunks: NotRequired[list[dict[str, JsonValue]]]
    context_text: NotRequired[str]
    evidence_status: NotRequired[Literal["sufficient", "insufficient"]]
