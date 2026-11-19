"""Opt-in paid model check, only using the committed public synthetic diff."""

import os
from pathlib import Path
from uuid import uuid4

import pytest

from backend.agents.code_review.graph import run_review
from backend.agents.code_review.state import ReviewInput
from backend.agents.contracts import ExecutionContext

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_live_model_reviews_public_sql_injection_diff():
    if os.environ.get("DEVAGENT_RUN_LIVE_REVIEW") != "1":
        pytest.skip("Explicit DEVAGENT_RUN_LIVE_REVIEW=1 is required for model requests")
    from backend.core.llm_factory import LLMFactory
    patch = Path(__file__).resolve().parents[2].joinpath("examples/diffs/sql_injection.diff").read_text(encoding="utf-8")
    try:
        result = await run_review(ReviewInput(patch=patch), context=ExecutionContext(
            user_id=uuid4(), session_id=uuid4(), request_id=uuid4()))
        assert result.status == "done", {"status": result.status, "error": result.error.model_dump() if result.error else None,
                                         "warnings": result.warnings}
        assert len(result.data.dimensions) == 3
        assert result.data.dimensions[1].findings, "The synthetic SQL injection was missed by the security dimension"
    finally:
        await LLMFactory.aclose()
