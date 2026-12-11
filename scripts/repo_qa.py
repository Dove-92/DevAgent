"""Trusted local register/index/ask CLI. Application role only, no schema changes."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

from backend.config import get_settings
from backend.core.logger import configure_logging


async def ask_question(repo_id, question, user_id):
    from backend.agents.repo_qa.graph import run_repo_qa
    from backend.agents.repo_qa.state import RepoQAInput
    from backend.agents.contracts import ExecutionContext
    session = uuid4()
    try:
        return await run_repo_qa(RepoQAInput(repo_id=repo_id, session_id=session, question=question),
            context=ExecutionContext(user_id=user_id, session_id=session, request_id=uuid4()))
    finally:
        module = sys.modules.get("backend.core.llm_factory")
        if module is not None:
            await module.LLMFactory.aclose()  # Same event loop that owns the pooled HTTP transport.


def main():
    parser = argparse.ArgumentParser(description="Standalone Repo QA. Answers send retrieved source to configured DeepSeek.")
    parser.add_argument("--user-id", type=UUID, required=True, help="Existing business user UUID (trusted local CLI, not HTTP authentication).")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    register.add_argument("--path", type=Path, required=True)
    register.add_argument("--alias", required=True)
    register.add_argument("--source-url", help="Public GitHub HTTPS source; metadata is inspected by the backend.")
    register.add_argument("--commit", help="Exact local snapshot Commit; required together with --source-url.")
    index = commands.add_parser("index")
    index.add_argument("--repo-id", type=UUID, required=True)
    smoke = commands.add_parser("smoke", help="Two real code chunks; read-only DB, no Milvus or LLM calls")
    smoke.add_argument("--repo-id", type=UUID, required=True)
    smoke.add_argument("--output", type=Path, required=True, help="New evidence file; never overwrite")
    smoke.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ask = commands.add_parser("ask")
    ask.add_argument("--repo-id", type=UUID, required=True)
    ask.add_argument("--question", required=True)
    args = parser.parse_args()
    if args.command == "register" and bool(args.source_url) != bool(args.commit):
        parser.error("--source-url and --commit must be supplied together")
    settings = get_settings()
    configure_logging(settings, stream=sys.stderr)
    if args.command == "smoke":
        from scripts.repo_qa_smoke import run_smoke, smoke_worker
        try:
            if args.worker:
                return smoke_worker(settings, args.user_id, args.repo_id, args.output)
            return run_smoke(args.user_id, args.repo_id, args.output)
        except (ValueError, OSError) as exc:
            print(json.dumps({"status": "blocked", "error_type": type(exc).__name__}))
            return 1
    from backend.core.knowledge_base import KnowledgeBaseClient, index_repository, release_models
    from backend.core.repo_access import RepositoryCatalog
    catalog, kb = None, None
    try:
        if args.command == "register":
            catalog = RepositoryCatalog(settings)
            source = {"source_url": args.source_url, "commit": args.commit} if args.source_url else {}
            result = {"repository": str(catalog.register(args.path, args.alias, args.user_id, **source)), "status": "not_indexed"}
        elif args.command == "index":
            catalog, kb = RepositoryCatalog(settings), KnowledgeBaseClient(settings)
            result = index_repository(args.repo_id, args.user_id, catalog, kb)
        else:
            result = asyncio.run(ask_question(args.repo_id, args.question, args.user_id)).model_dump(mode="json")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return {"done": 0, "partial": 2, "failed": 1}.get(result["status"], 0)
    except Exception as exc:
        from backend.core.exceptions import DevAgentBaseError
        code = exc.code if isinstance(exc, DevAgentBaseError) else "REPO_QA_FAILED"
        print(json.dumps({"status": "failed", "error": {"code": code, "message": "Repository operation failed; check configuration and diagnostics."}}))
        return 1
    finally:
        if kb is not None: kb.close()
        if catalog is not None: catalog.close()
        release_models()


if __name__ == "__main__":
    raise SystemExit(main())
