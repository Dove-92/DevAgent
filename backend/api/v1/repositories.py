"""Owner-scoped public intake, repository selection and fixed-commit source reads."""
import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import select
from starlette.responses import JSONResponse

from backend.api.v1.reports import report_user
from backend.db.models import Repository
from backend.dependencies import get_app_database, get_app_settings
from backend.mcp.dev_tools_server import ReadFile, read_local
from backend.core.repo_access import readable_repository_condition, non_workcopy_condition
from backend.core.workcopies import (CreateWorkcopy, DraftWrite, DraftDelete, SaveVersion,
    create_workcopy, open_workcopy, list_workcopies, workcopy_files, workcopy_file,
    change_draft, workcopy_diff, workcopy_versions, save_workcopy_version)
from backend.agents.contracts import CommitSHA, RelativePath

router = APIRouter()

from backend.core.github_repository import GithubIntakeRequest,intake_repository


@router.post('/repositories/github',status_code=201)
async def register_public_github(body: GithubIntakeRequest,user=Depends(report_user),settings=Depends(get_app_settings)):
    from backend.core.repo_errors import RepositoryError
    from sqlalchemy.exc import IntegrityError
    # Join the acquisition thread before cancellation exits; it owns cleanup/registration.
    job=asyncio.create_task(asyncio.to_thread(intake_repository,settings,user.id,body))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        try:await asyncio.shield(job)
        except Exception:pass
        raise
    except RepositoryError as exc:
        status={'GITHUB_LIMIT':413,'GITHUB_TIMEOUT':504,'GITHUB_UNAVAILABLE':502,'USER_NOT_INITIALIZED':404}.get(exc.code,422)
        return JSONResponse(status_code=status,content={'error':{'code':exc.code,'message':str(exc)}})
    except IntegrityError:
        return JSONResponse(status_code=409,content={'error':{'code':'REPOSITORY_CONFLICT','message':'This alias/version is already registered for the current user.'}})


def public_repository(row):
    metadata = row.source_metadata
    return {'id':str(row.id),'alias':row.alias,'source_url':row.source_url,
            'index_status':row.index_status,'indexed_commit':row.indexed_commit,
            'fixed_commit':metadata.get('fetched_commit') or row.indexed_commit,'read_only':True}


async def workcopy_call(function, *args):
    from backend.core.repo_errors import RepositoryError
    job = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(job)
        except Exception:
            pass
        raise
    except RepositoryError as exc:
        status = 404 if exc.code == 'REPOSITORY_NOT_FOUND' else 409
        return JSONResponse(status_code=status, content={'error': {'code': exc.code, 'message': str(exc)}})
    except (OSError, ValidationError):
        return JSONResponse(status_code=409, content={'error': {'code': 'WORKCOPY_UNAVAILABLE',
            'message': '工作副本目录或来源记录异常，请联系管理员核查；未覆盖已有文件。'}})


@router.post('/repositories/public/{repo_id}/workcopy')
async def create_public_workcopy(repo_id: UUID, body: CreateWorkcopy, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(create_workcopy, settings, user.id, repo_id, body)


@router.get('/repositories/workcopies')
async def get_workcopies(user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(list_workcopies, settings, user.id)


@router.get('/repositories/workcopies/{repo_id}')
async def get_workcopy(repo_id: UUID, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(open_workcopy, settings, user.id, repo_id)


@router.get('/repositories/workcopies/{repo_id}/files')
async def get_workcopy_files(repo_id: UUID, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(workcopy_files, settings, user.id, repo_id)


@router.get('/repositories/workcopies/{repo_id}/file')
async def get_workcopy_file(repo_id: UUID, path: RelativePath, commit: CommitSHA | None = None,
        user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(workcopy_file, settings, user.id, repo_id, path, commit)


@router.put('/repositories/workcopies/{repo_id}/file')
async def put_workcopy_file(repo_id: UUID, body: DraftWrite, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(change_draft, settings, user.id, repo_id, body)


@router.delete('/repositories/workcopies/{repo_id}/file')
async def delete_workcopy_file(repo_id: UUID, body: DraftDelete, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(change_draft, settings, user.id, repo_id, body, True)


@router.get('/repositories/workcopies/{repo_id}/versions')
async def get_workcopy_versions(repo_id: UUID, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(workcopy_versions, settings, user.id, repo_id)


@router.post('/repositories/workcopies/{repo_id}/versions')
async def post_workcopy_version(repo_id: UUID, body: SaveVersion, user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(save_workcopy_version, settings, user.id, repo_id, body)


@router.get('/repositories/workcopies/{repo_id}/diff')
async def get_workcopy_diff(repo_id: UUID, base: CommitSHA | None = None, head: CommitSHA | None = None,
        user=Depends(report_user), settings=Depends(get_app_settings)):
    return await workcopy_call(workcopy_diff, settings, user.id, repo_id, base, head)


@router.get('/repositories/public')
async def list_public_repositories(user=Depends(report_user),database=Depends(get_app_database),settings=Depends(get_app_settings)):
    async with database.session() as db:
        rows = (await db.scalars(select(Repository).where(Repository.id.in_(settings.public_repository_ids), non_workcopy_condition(),
            readable_repository_condition(user.id,settings)).order_by(Repository.alias).limit(300))).all()
        return {'items':[public_repository(row) for row in rows]}


@router.get('/repositories/public/{repo_id}')
async def get_public_repository(repo_id: UUID,user=Depends(report_user),database=Depends(get_app_database),settings=Depends(get_app_settings)):
    async with database.session() as db:
        row = await db.scalar(select(Repository).where(Repository.id==repo_id,
            Repository.id.in_(settings.public_repository_ids),non_workcopy_condition(),readable_repository_condition(user.id,settings)))
        if row is None:raise HTTPException(404)
        return {**public_repository(row),'source_metadata':row.source_metadata}


@router.get('/repositories/{repo_id}/intake')
async def get_intake(repo_id: UUID,user=Depends(report_user),database=Depends(get_app_database)):
    async with database.session() as db:
        row=await db.scalar(select(Repository).where(Repository.id==repo_id,Repository.owner_id==user.id))
        if row is None:raise HTTPException(404)
        return {'id':str(row.id),'alias':row.alias,'source_url':row.source_url,
            'source_metadata':row.source_metadata,'index_status':row.index_status,'indexed_commit':row.indexed_commit}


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
