"""Read-only repository selection/source endpoints for the Vue client."""
import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import select

from backend.api.v1.reports import report_user
from backend.db.models import Repository
from backend.dependencies import get_app_database, get_app_settings
from backend.mcp.dev_tools_server import ReadFile, read_local

router = APIRouter()


@router.get('/repositories')
async def list_repositories(user=Depends(report_user), database=Depends(get_app_database)):
    async with database.session() as db:
        rows = (await db.scalars(select(Repository).where(Repository.owner_id == user.id)
                                .order_by(Repository.alias).limit(300))).all()
        return {'items': [{'id': str(row.id), 'alias': row.alias, 'index_status': row.index_status,
                           'indexed_commit': row.indexed_commit} for row in rows]}


@router.get('/repositories/{repo_id}/source')
async def get_source(repo_id: UUID, commit: str, path: str, start_line: int = Query(1, ge=1),
                     end_line: int = Query(..., ge=1), user=Depends(report_user), settings=Depends(get_app_settings)):
    try:
        request = ReadFile(repo_id=repo_id, commit=commit, path=path, start_line=start_line, end_line=end_line)
    except ValidationError:
        raise HTTPException(422) from None
    from backend.core.exceptions import DevAgentBaseError
    try:
        return await asyncio.to_thread(read_local, settings, user.id, request)
    except DevAgentBaseError as exc:
        if exc.code == 'REPOSITORY_NOT_FOUND':
            raise HTTPException(404) from None
        raise
