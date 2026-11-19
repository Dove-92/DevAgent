"""Repository errors shared by lightweight model workers and service code."""
from backend.core.exceptions import DevAgentBaseError

class RepositoryError(DevAgentBaseError):
    code = "REPOSITORY_UNAVAILABLE"


def failure(code: str, message: str):
    error = RepositoryError(message)
    error.code = code
    return error

