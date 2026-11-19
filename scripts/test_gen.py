"""Trusted local CLI; user-id is not a substitute for future HTTP JWT authentication."""
import argparse
import asyncio
import json
import sys
from uuid import UUID, uuid4


async def generate(request, context):
    from backend.agents.test_gen.graph import run_test_gen
    try:
        return await run_test_gen(request, context=context)
    finally:
        module = sys.modules.get("backend.core.llm_factory")
        if module is not None:
            await module.LLMFactory.aclose()


def main():
    parser = argparse.ArgumentParser(description="Generate tests using configured DeepSeek, execute ONLY in fixed Docker sandbox.")
    parser.add_argument("--user-id", required=True, type=UUID)
    parser.add_argument("--repo-id", required=True, type=UUID)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--path", required=True)
    parser.add_argument("--symbol")
    parser.add_argument("--expected-behavior", required=True)
    args = parser.parse_args()
    from backend.agents.contracts import ExecutionContext
    from backend.agents.test_gen.state import TestGenInput
    from backend.config import get_settings
    from backend.core.logger import configure_logging
    configure_logging(get_settings(), stream=sys.stderr)
    context = ExecutionContext(user_id=args.user_id, session_id=uuid4(), request_id=uuid4())
    request = TestGenInput(repo_id=args.repo_id, commit=args.commit, path=args.path, symbol=args.symbol,
                           expected_behavior=args.expected_behavior, session_id=context.session_id)
    result = asyncio.run(generate(request, context))
    print(result.model_dump_json(indent=2))
    return {"done": 0, "partial": 2, "failed": 1}[result.status]


if __name__ == "__main__":
    raise SystemExit(main())
