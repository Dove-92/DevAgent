"""Trusted local diagnosis CLI. Raw traceback paths never become file read requests."""
import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID, uuid4


async def diagnose(request, context):
    from backend.agents.bug_locator.graph import run_bug_locator
    try:
        return await run_bug_locator(request, context=context)
    finally:
        module = sys.modules.get("backend.core.llm_factory")
        if module is not None:
            await module.LLMFactory.aclose()


def main():
    parser = argparse.ArgumentParser(description="Diagnose using fixed code evidence and configured DeepSeek; never modify source.")
    parser.add_argument("--user-id", required=True, type=UUID)
    parser.add_argument("--repo-id", required=True, type=UUID)
    parser.add_argument("--traceback-file", required=True, type=Path)
    parser.add_argument("--commit")
    args = parser.parse_args()
    from backend.agents.bug_locator.state import BugLocatorInput
    from backend.agents.contracts import ExecutionContext
    from backend.config import get_settings
    from backend.core.logger import configure_logging
    from backend.core.knowledge_base import release_models
    configure_logging(get_settings(), stream=sys.stderr)
    if not args.traceback_file.is_file() or args.traceback_file.stat().st_size > 65536:
        parser.error("Traceback input must be an explicit UTF-8 text file up to 64 KiB.")
    context = ExecutionContext(user_id=args.user_id, session_id=uuid4(), request_id=uuid4())
    try:
        request = BugLocatorInput(repo_id=args.repo_id, session_id=context.session_id, commit=args.commit,
                                   traceback=args.traceback_file.read_text(encoding="utf-8"))
        response = asyncio.run(diagnose(request, context))
        print(response.model_dump_json(indent=2))
        return {"done": 0, "partial": 2, "failed": 1}[response.status]
    finally:
        release_models()


if __name__ == "__main__":
    raise SystemExit(main())
