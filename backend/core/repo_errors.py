"""Repository errors shared by lightweight model workers and service code."""
from backend.core.exceptions import DevAgentBaseError

class RepositoryError(DevAgentBaseError):
    code = "REPOSITORY_UNAVAILABLE"


class RepositoryScopeRejected(RepositoryError):
    code = 'REPOSITORY_SCOPE_REJECTED'


class WorkcopyExecutionDisabled(RepositoryScopeRejected):
    code = 'WORKCOPY_EXECUTION_NOT_ENABLED'


def failure(code: str, message: str):
    error = RepositoryError(message)
    error.code = code
    return error

