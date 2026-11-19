"""Adapted from EduAgent/backend/core/exceptions.py; no education pipeline errors."""

from typing import Any


class DevAgentBaseError(Exception):
    """Keep the original agent/details context and add explicit error semantics."""

    code = "DEVAGENT_ERROR"
    retryable = False

    def __init__(
        self, message: str, agent_type: str = "", details: dict | None = None,
        *, retryable: bool | None = None,
    ):
        super().__init__(message)
        self.agent_type = agent_type
        self.details = dict(details) if details is not None else {}
        if retryable is not None:
            self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        from backend.core.logger import redact

        # Internal details are not automatically exposed in public error responses.
        return redact(dict(
            code=self.code, message=str(self), agent_type=self.agent_type,
            retryable=self.retryable,
        ))


class MissingConfigError(DevAgentBaseError):
    code = "MISSING_CONFIG"


class LLMAPIError(DevAgentBaseError):
    code = "LLM_API_ERROR"
    retryable = True  # Callers must override for authentication/other permanent failures.


class AgentExecutionError(DevAgentBaseError):
    code = "AGENT_EXECUTION_FAILED"


class AgentUnavailableError(AgentExecutionError):
    code = "AGENT_UNAVAILABLE"


class IntentRouteError(DevAgentBaseError):
    code = "ROUTING_FAILED"


class MilvusConnectionError(DevAgentBaseError):
    code = "MILVUS_UNAVAILABLE"
    retryable = True


class FileParseError(DevAgentBaseError):
    code = "FILE_PARSE_FAILED"


class InvalidInputError(DevAgentBaseError):
    code = "INVALID_INPUT"


class AuthenticationError(DevAgentBaseError):
    code = "UNAUTHENTICATED"
