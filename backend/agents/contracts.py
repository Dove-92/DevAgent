"""Shared contracts adapted from EduAgent's Pydantic results and grouped State.

No dispatch, graph compilation, authorization or external tool execution here.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Generic, Literal, TypeVar, TypedDict
from uuid import UUID

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

AgentType = Literal["code_review", "repo_qa", "test_gen", "bug_locator"]
TerminalStatus = Literal["done", "partial", "failed"]
CommitSHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
ContentHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0, strict=True)]
Milliseconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


def nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("Nonblank text without NUL is required.")
    return value


Text = Annotated[str, AfterValidator(nonblank)]


def relative_path(value: str) -> str:
    # Lexical validation only; realpath/junction/secret-file checks belong to repo_access.
    if (not value or value != value.strip() or "\\" in value or ":" in value
            or any(ord(c) < 32 for c in value)
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("A canonical repository-relative POSIX path is required.")
    return value


RelativePath = Annotated[str, StringConstraints(max_length=1024), AfterValidator(relative_path)]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ExecutionContext(ContractModel):
    """Created by a trusted caller after authentication; never from request payload."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    user_id: UUID
    session_id: UUID
    request_id: UUID  # Same ID as the eventual persisted Report.
    use_mcp: bool = Field(default=False, exclude=True, repr=False)  # Trusted HTTP execution policy; CLI stays explicit local-core.
    emit: Callable[[Literal["progress", "token"], dict[str, JsonValue]], Awaitable[None]] | None = Field(
        default=None, exclude=True, repr=False,
    )  # Optional server-injected observer, not serialized State or an event bus.


class AgentError(ContractModel):
    code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
    message: Text  # Public safe text, not str(exception); use the existing logger for logs.
    retryable: bool = False


class LineRange(ContractModel):
    start_line: int = Field(ge=1, strict=True)
    end_line: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def ordered_lines(self):
        if self.end_line < self.start_line:
            raise ValueError("Line range must be ordered.")
        return self


class SourceRef(LineRange):
    kind: Literal["code"] = "code"
    repository: UUID
    commit: CommitSHA
    file_path: RelativePath
    symbol: str | None = None
    content_hash: ContentHash


class DiffSourceRef(LineRange):
    kind: Literal["diff"] = "diff"
    patch_hash: ContentHash
    file_path: RelativePath
    side: Literal["LEFT", "RIGHT"]


DataT = TypeVar("DataT")


class AgentResponse(ContractModel, Generic[DataT]):
    schema_version: Literal[1] = 1
    task_type: AgentType
    status: TerminalStatus
    content: Text
    data: DataT | None = None
    warnings: list[str] = Field(default_factory=list)
    error: AgentError | None = None

    @model_validator(mode="after")
    def terminal_shape(self):
        if self.status == "failed" and self.error is None:
            raise ValueError("A failed response requires a public error.")
        if self.status in ("done", "partial") and self.data is None:
            raise ValueError("Completed or partial responses require typed data.")
        if self.status == "done" and self.error is not None:
            raise ValueError("A completed response cannot contain an error.")
        return self


class AgentState(TypedDict):
    """Validate Pydantic at boundaries; nodes exchange JSON-native updates.

    Identity, sessions, clients, locks and vectors are not stored here.
    Only messages has a reducer; dimension results have one node writer.
    """

    messages: Annotated[list[BaseMessage], add_messages]
    request_id: str
    task_type: AgentType
    input: dict[str, JsonValue]  # Validated Input.model_dump(mode="json").
    status: Literal["processing", "done", "partial", "failed"]
    result: dict[str, JsonValue] | None  # Validated Response.model_dump(mode="json").
    warnings: list[str]
    error: dict[str, JsonValue] | None
