"""A deterministic policy for explaining retry behavior."""

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def should_retry(status_code, attempt):
    """Retry transient HTTP errors only while attempt is less than two."""
    return status_code in RETRYABLE_STATUS_CODES and attempt < 2
