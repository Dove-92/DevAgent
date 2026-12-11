"""Trusted local CLI for the standalone patch review; no database or HTTP service."""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError
from backend.agents.code_review.graph import run_review
from backend.agents.code_review.state import ReviewInput
from backend.agents.contracts import ExecutionContext
from backend.config import get_settings
from backend.core.diff_parser import MAX_PATCH_BYTES
from backend.core.logger import configure_logging


async def review_patch(patch: str, *, repo_id=None, context_commit=None, user_id=None):
    context = ExecutionContext(user_id=user_id or uuid4(), session_id=uuid4(), request_id=uuid4())
    try:
        return await run_review(ReviewInput(patch=patch, repo_id=repo_id, context_commit=context_commit), context=context)
    finally:
        # Also close clients on cancellation/failed review, without importing unused adapters.
        module = sys.modules.get("backend.core.llm_factory")
        if module is not None:
            await module.LLMFactory.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Review a local Git diff using the configured model (sends diff to provider).")
    parser.add_argument("--patch", required=True, type=Path, help="Explicit local .diff/.patch input; repository reads require --context-commit.")
    parser.add_argument('--repo-id', help='Existing repository UUID for optional authorized context.')
    parser.add_argument('--context-commit', help='Opt in to bounded same-file source context at this exact HEAD SHA.')
    parser.add_argument('--user-id', help='Trusted local CLI owner UUID; HTTP uses the authenticated user instead.')
    args = parser.parse_args()
    if args.context_commit and not (args.repo_id and args.user_id):
        parser.error('--context-commit requires --repo-id and --user-id; no account is inferred.')
    try:
        with args.patch.open("rb") as stream:
            raw = stream.read(MAX_PATCH_BYTES + 1)
        if len(raw) > MAX_PATCH_BYTES:
            parser.error("Patch exceeds 256 KiB.")
        patch = raw.decode("utf-8")
        configure_logging(get_settings(), stream=sys.stderr)
        response = asyncio.run(review_patch(patch, repo_id=args.repo_id, context_commit=args.context_commit, user_id=args.user_id))
    except (OSError, UnicodeError):
        parser.error("Cannot read a bounded UTF-8 patch file.")
    except ValidationError:
        parser.error("Patch or service configuration failed validation; no sensitive input is printed.")
    print(response.model_dump_json(indent=2))
    return {"done": 0, "partial": 2, "failed": 1}[response.status]


if __name__ == "__main__":
    raise SystemExit(main())
