"""Leaf-only retry classification extracted from the completed Code Review flow."""

import httpx
from langchain_core.exceptions import OutputParserException
from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from pydantic import ValidationError

from backend.core.exceptions import DevAgentBaseError


def is_retryable(exc):
    return (isinstance(exc, (TimeoutError, httpx.TransportError, APIConnectionError, APITimeoutError,
                             RateLimitError, ValidationError, OutputParserException))
            or isinstance(exc, APIStatusError) and exc.status_code >= 500
            or isinstance(exc, DevAgentBaseError) and exc.retryable)
