"""Authenticated task submission, owner-filtered reports and SSE."""
import asyncio
import json
import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, HTTPException
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from backend.core.orchestrator import OrchestratorRequest
from backend.core.reports import ReportService, ReportStore, terminal_events
from backend.dependencies import bearer_scheme, get_app_database, get_app_settings, get_current_user

router = APIRouter()


async def report_user(credentials=Depends(bearer_scheme), settings=Depends(get_app_settings),
                      database=Depends(get_app_database)):
    # FastAPI 0.117 keeps yielded dependencies for the SSE lifetime; close auth DB now.
    async with database.session() as db:
        return await get_current_user(credentials=credentials, db=db, settings=settings)


async def get_report_service(request: Request):
    if request.app.state.report_service is None:
        request.app.state.report_service = ReportService(ReportStore(get_app_database(request), get_app_settings(request)))
    await request.app.state.report_service.initialize()
    return request.app.state.report_service


@router.post('/unified/chat', status_code=202)
async def submit_unified(body: OrchestratorRequest, user=Depends(report_user), service=Depends(get_report_service)):
    from backend.core.repo_errors import RepositoryError
    try:
        return await service.submit(body, user.id)
    except RepositoryError as exc:
        if exc.code in ('WORKCOPY_COMMIT_MISMATCH', 'WORKCOPY_SAVE_INCOMPLETE', 'REPOSITORY_ASSESSMENT_REQUIRED'):
            return JSONResponse(status_code=409, content={'error': {'code': exc.code, 'message': str(exc)}})
        raise


@router.get('/reports')
async def list_reports(limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0),
                       user=Depends(report_user), service=Depends(get_report_service)):
    return {'items': await service.store.list(user.id, limit, offset), 'limit': limit, 'offset': offset}


@router.get('/reports/{report_id}')
async def get_report(report_id: UUID, user=Depends(report_user), service=Depends(get_report_service)):
    return await service.store.get(report_id, user.id)


@router.get('/reports/{report_id}/artifact')
async def get_artifact(report_id: UUID, user=Depends(report_user), service=Depends(get_report_service)):
    report = await service.store.get(report_id, user.id)
    result = report.get('result') or {}
    responses = [step.get('response', {}) for step in result.get('steps', [])] or [result]
    artifact = next((item.get('data', {}).get('artifact') for item in responses
                     if item.get('task_type') == 'test_gen' and item.get('data')), None)
    if not artifact or artifact.get('report_id') != str(report_id):
        raise HTTPException(404)
    from backend.agents.contracts import ExecutionContext
    from backend.core.test_context import verified_artifact
    context = ExecutionContext(user_id=user.id, session_id=report['session_id'], request_id=report_id)
    def load():
        directory, manifest = verified_artifact(report_id, context, 'python311-basic')
        raw = (directory / 'generated/test_generated.py').read_bytes()
        if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != artifact.get('content_hash') or manifest['artifact'] != artifact:
            raise HTTPException(409)
        return {'name': 'test_generated.py', 'content': raw.decode('utf-8')}
    return await asyncio.to_thread(load)


def _sse(event, data):
    return {'event': event, 'data': json.dumps(data, ensure_ascii=False)}


@router.get('/reports/{report_id}/events')
async def stream_report(report_id: UUID, request: Request, user=Depends(report_user),
                        service=Depends(get_report_service)):
    # Authorize before sending headers; subscribe then re-read closes the terminal race.
    await service.store.get(report_id, user.id)

    async def events():
        async with service.bus.subscribe(report_id) as queue:
            report = await service.store.get(report_id, user.id)
            if report['status'] != 'processing':
                for event, data in terminal_events(report):
                    yield _sse(event, data)
                return
            yield _sse('progress', {'report_id': str(report_id), 'stage': 'current', 'status': 'processing'})
            while not await request.is_disconnected():
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield {'comment': 'keep-alive'}
                    continue
                yield _sse(event, data)
                if event == 'done':
                    return

    return EventSourceResponse(events(), headers={'Cache-Control': 'no-store'}, ping=15)
