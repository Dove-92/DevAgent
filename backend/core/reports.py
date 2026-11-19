"""Single-process report execution adapted from EduAgent's retained background tasks."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select, update

from backend.agents.contracts import ExecutionContext
from backend.core.logger import get_logger, redact
from backend.core.orchestrator import OrchestratorRequest, _resolve_repo_id, run_orchestrator
from backend.db.models import Report, Repository

logger = get_logger(__name__)


def safe_json(value):
    # Keep payload structure usable; redact secret-bearing strings and credential keys.
    if isinstance(value, dict):
        return {key: (redact({key: item})[key] if key not in ('payload', 'input', 'messages')
                      else safe_json(item)) for key, item in value.items()}
    return redact(value)


def public_report(row):
    return dict(report_id=str(row.id), session_id=str(row.session_id), task_type=row.task_type,
                status=row.status, input=row.input, result=row.result,
                error=({'code': row.error_code, 'message': row.error_message} if row.error_code else None),
                created_at=row.created_at.isoformat(),
                finished_at=row.finished_at.isoformat() if row.finished_at else None)


class ReportStore:
    def __init__(self, database):
        self.database = database

    async def recover(self):
        async with self.database.session() as db:
            await db.execute(update(Report).where(Report.status == 'processing').values(
                status='interrupted', error_code='INTERRUPTED', error_message='Service restarted; resubmit the task.',
                finished_at=datetime.now(timezone.utc)))

    async def create(self, request, user_id, report_id):
        try:
            repo_id = _resolve_repo_id(request)
        except ValueError:
            raise HTTPException(422, 'Invalid repository input.') from None
        async with self.database.session() as db:
            if repo_id is not None:
                owned = await db.scalar(select(Repository.id).where(
                    Repository.id == UUID(repo_id), Repository.owner_id == user_id))
                if owned is None:
                    raise HTTPException(404)
            db.add(Report(id=report_id, user_id=user_id, repo_id=UUID(repo_id) if repo_id else None,
                          session_id=request.session_id,
                          task_type='auto' if request.task_type == 'review_then_test' else request.task_type,
                          status='processing', input=safe_json(request.model_dump(mode='json'))))

    async def get(self, report_id, user_id):
        async with self.database.session() as db:
            row = await db.scalar(select(Report).where(Report.id == report_id, Report.user_id == user_id))
            if row is None:
                raise HTTPException(404)
            return public_report(row)

    async def list(self, user_id, limit, offset):
        async with self.database.session() as db:
            rows = (await db.scalars(select(Report).where(Report.user_id == user_id).order_by(
                Report.created_at.desc(), Report.id).limit(limit).offset(offset))).all()
            return [public_report(row) for row in rows]

    async def finish(self, report_id, user_id, status, result=None, code=None, message=None):
        async with self.database.session() as db:
            changed = await db.execute(update(Report).where(
                Report.id == report_id, Report.user_id == user_id, Report.status == 'processing').values(
                status=status, result=safe_json(result) if result is not None else None,
                error_code=code, error_message=message, finished_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise RuntimeError('Report was not processing.')


class EventBus:
    def __init__(self):
        self.subscribers = {}

    @asynccontextmanager
    async def subscribe(self, report_id):
        queue = asyncio.Queue(maxsize=128)
        self.subscribers.setdefault(report_id, set()).add(queue)
        try:
            yield queue
        finally:
            self.subscribers[report_id].discard(queue)
            if not self.subscribers[report_id]:
                del self.subscribers[report_id]

    def publish(self, report_id, event, data):
        for queue in self.subscribers.get(report_id, ()):
            if queue.full():
                if event in ('progress', 'token'):
                    continue
                queue.get_nowait()
            queue.put_nowait((event, safe_json({'report_id': str(report_id), **data})))


def terminal_events(report):
    if report['status'] in ('failed', 'interrupted'):
        yield 'error', {'report_id': report['report_id'], **report['error']}
    else:
        yield 'result', {'report_id': report['report_id'], 'status': report['status'], 'result': report['result']}
    yield 'done', {'report_id': report['report_id'], 'status': report['status'], 'report_saved': True}


class ReportService:
    def __init__(self, store):
        self.store, self.bus = store, EventBus()
        self.tasks = {}
        self.submit_lock, self.execution_lock = asyncio.Lock(), asyncio.Lock()
        self.initialized = False
        self.closing = False

    async def initialize(self):
        async with self.submit_lock:
            if not self.initialized:
                await self.store.recover()
                self.initialized = True

    async def submit(self, request, user_id):
        async with self.submit_lock:
            if self.closing or len(self.tasks) >= 2:
                raise HTTPException(429)
            if not self.initialized:
                await self.store.recover()
                self.initialized = True
            report_id = uuid4()
            await self.store.create(request, user_id, report_id)  # Commit before scheduling.
            task = asyncio.create_task(self.run(report_id, request, user_id))
            self.tasks[task] = (report_id, user_id)
            task.add_done_callback(lambda completed: self.tasks.pop(completed, None))
            return {'report_id': str(report_id), 'status': 'processing',
                    'events_url': f'/api/v1/reports/{report_id}/events',
                    'result_url': f'/api/v1/reports/{report_id}'}

    async def run(self, report_id, request, user_id):
        async def emit(event, data):
            self.bus.publish(report_id, event, data)
        try:
            async with self.execution_lock:
                await emit('progress', {'stage': 'started', 'status': 'processing'})
                context = ExecutionContext(user_id=user_id, session_id=request.session_id,
                                           request_id=report_id, emit=emit, use_mcp=True)
                result = await run_orchestrator(request, context=context)
                error = result.error
                await self.store.finish(report_id, user_id, result.status, result.model_dump(mode='json'),
                                        error.code if error else None, error.message if error else None)
                for event, data in terminal_events({'report_id': str(report_id), 'status': result.status,
                        'result': safe_json(result.model_dump(mode='json')),
                        'error': error.model_dump() if error else None}):
                    self.bus.publish(report_id, event, data)
        except asyncio.CancelledError:
            await self._failed(report_id, user_id, 'INTERRUPTED', 'Task interrupted by service shutdown.', 'interrupted')
            raise
        except Exception as exc:
            logger.error('report.execution_failed', error_type=type(exc).__name__)
            await self._failed(report_id, user_id, 'TASK_FAILED', 'Task could not complete.')

    async def _failed(self, report_id, user_id, code, message, status='failed'):
        saved = False
        try:
            await self.store.finish(report_id, user_id, status, code=code, message=message)
            saved = True
        except Exception as exc:
            logger.error('report.persistence_failed', error_type=type(exc).__name__)
        self.bus.publish(report_id, 'error', {'code': code if saved else 'PERSISTENCE_FAILED',
                                             'message': message if saved else 'Report could not be saved.'})
        self.bus.publish(report_id, 'done', {'status': status, 'report_saved': saved})

    async def aclose(self):
        self.closing = True
        pending = list(self.tasks.items())
        tasks = [task for task, _ in pending]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # A task cancelled before its coroutine first runs cannot enter run()'s finally path.
        for _, (report_id, user_id) in pending:
            try:
                row = await self.store.get(report_id, user_id)
                if row['status'] == 'processing':
                    await self._failed(report_id, user_id, 'INTERRUPTED', 'Task interrupted by service shutdown.', 'interrupted')
            except Exception as exc:
                logger.error('report.shutdown_save_failed', error_type=type(exc).__name__)
