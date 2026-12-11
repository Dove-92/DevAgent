"""Single-process report execution and task-state coordination."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update

from backend.agents.contracts import ExecutionContext, HistoricalTaskContext, ReportReference
from backend.core.logger import get_logger, redact, request_id_context
from backend.core.orchestrator import OrchestratorRequest, _resolve_repo_id, run_orchestrator
from backend.db.models import Report, Repository
from backend.core.repository_scoring import enforce_repository_scope
from backend.core.repo_access import readable_repository_condition
from backend.config import get_settings

logger = get_logger(__name__)
_AGENT_TASKS = ('code_review', 'repo_qa', 'test_gen', 'bug_locator')


def report_step(report, task_type):
    result = report.get('result') or {}
    steps = result.get('steps') or []
    if steps:
        matches = [step for step in steps if step.get('task_type') == task_type]
        if len(matches) != 1:
            raise ValueError('The report does not contain one matching executed task.')
        return matches[0]
    if result.get('task_type') == task_type or report.get('task_type') == task_type:
        return {'task_type': task_type, 'response': result, 'input': {}}
    raise ValueError('The report does not contain the requested task.')


def report_task_input(report, task_type):
    step = report_step(report, task_type)
    request = report.get('input') or {}
    payload = request.get('payload') or {}
    if request.get('task_type') == 'review_then_test':
        payload = payload.get(task_type) or {}
    value = {**payload, **(step.get('input') or {})}
    repo_id = value.get('repo_id') or request.get('repo_id') or report.get('repo_id')
    if repo_id:
        value['repo_id'] = repo_id
    return value


def selected_report_context(report, reference: ReportReference):
    """Project one actual stored result; never use dialogue to invent evidence."""
    if str(report['report_id']) != str(reference.report_id):
        raise ValueError('Report reference mismatch.')
    step = report_step(report, reference.task_type)
    response = step.get('response') or {}
    data = response.get('data') or {}
    source_input = report_task_input(report, reference.task_type)
    task_input = {key: source_input[key] for key in
                  ('repo_id', 'commit', 'context_commit', 'path', 'symbol', 'expected_behavior', 'profile')
                  if key in source_input}
    result = {'error': response.get('error') if response else report.get('error'), 'warnings': response.get('warnings', [])}
    if reference.task_type == 'code_review':
        findings = data.get('findings') or []
        if reference.finding_index is not None:
            if reference.finding_index > len(findings):
                raise ValueError('Requested finding does not exist in this report.')
            selected = [(reference.finding_index, findings[reference.finding_index - 1])]
        else:
            selected = list(enumerate(findings[:8], 1))
        result.update(findings=[{'index': index, **finding} for index, finding in selected],
                      findings_total=len(findings), omitted_findings=max(0, len(findings) - len(selected)))
    elif reference.task_type == 'test_gen':
        result.update({key: data.get(key) for key in ('execution', 'scenarios', 'artifact')})
    elif reference.task_type == 'repo_qa':
        result.update({key: data.get(key) for key in ('answer', 'sources', 'retrieval', 'evidence_status')})
    else:
        result.update({key: data.get(key) for key in ('exception', 'candidates', 'frames', 'limitations', 'commit')})
    return HistoricalTaskContext(reference=reference, status=response.get('status') or report['status'],
                                 repo_id=source_input.get('repo_id'), task_input=task_input, result=result)


def safe_json(value):
    # Keep payload structure usable; redact secret-bearing strings and credential keys.
    if isinstance(value, dict):
        return {key: (redact({key: item})[key] if key not in ('payload', 'input', 'messages', 'submitted')
                      else safe_json(item)) for key, item in value.items()}
    return redact(value)


def public_report(row):
    return dict(report_id=str(row.id), session_id=str(row.session_id), task_type=row.task_type,
                status=row.status, input=row.input, result=row.result,
                error=({'code': row.error_code, 'message': row.error_message} if row.error_code else None),
                created_at=row.created_at.isoformat(),
                finished_at=row.finished_at.isoformat() if row.finished_at else None)


class ReportStore:
    def __init__(self, database, settings=None):
        self.database = database
        self.settings = settings

    async def recover(self):
        async with self.database.session() as db:
            await db.execute(update(Report).where(Report.status == 'processing').values(
                status='interrupted', error_code='INTERRUPTED', error_message='Service restarted; resubmit the task.',
                finished_at=datetime.now(timezone.utc)))

    async def create(self, request, user_id, report_id):
        snapshot = None
        try:
            repo_id = _resolve_repo_id(request)
        except ValueError:
            raise HTTPException(422, 'Invalid repository input.') from None
        async with self.database.session() as db:
            if repo_id is not None:
                owned = await db.scalar(select(Repository.id).where(
                    Repository.id == UUID(repo_id), readable_repository_condition(user_id, self.settings or get_settings())))
                if owned is None:
                    raise HTTPException(404)
                raw = await db.scalar(select(Repository.source_metadata).where(
                    Repository.id == UUID(repo_id), readable_repository_condition(user_id, self.settings or get_settings())))
                if isinstance(raw, dict) and raw.get('source_kind') == 'user_workcopy':
                    from backend.core.dynamic_source import bind_task_snapshot
                    snapshot = await asyncio.to_thread(bind_task_snapshot, self.settings or get_settings(),
                        user_id, UUID(repo_id), request.payload, request.task_type)
                else:
                    enforce_repository_scope(raw)
            saved_input = request.model_dump(mode='json')
            if snapshot:
                saved_input['repository_snapshot'] = snapshot.model_dump(mode='json')
            db.add(Report(id=report_id, user_id=user_id, repo_id=UUID(repo_id) if repo_id else None,
                          session_id=request.session_id,
                          task_type='auto' if request.task_type == 'review_then_test' else request.task_type,
                          status='processing', input=safe_json(saved_input)))
        return snapshot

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

    async def history_candidates(self, user_id, session_id, exclude_report_id, task_type=None):
        actual_task = func.coalesce(Report.result['task_type'].astext, Report.task_type)
        first = Report.result['steps'][0]['response']
        second = Report.result['steps'][1]['response']
        conditions = [Report.user_id == user_id, Report.session_id == session_id,
                      Report.id != exclude_report_id, Report.status != 'processing',
                      or_(actual_task.in_((*_AGENT_TASKS, 'review_then_test')), Report.task_type.in_(_AGENT_TASKS))]
        if task_type is not None:
            conditions.append(or_(actual_task == task_type, first['task_type'].astext == task_type,
                                  second['task_type'].astext == task_type, Report.task_type == task_type))
        # Read metadata and a few paths only, not every report's complete JSON input/result.
        columns = [Report.id, Report.repo_id, Report.status, Report.created_at, actual_task.label('task_type'),
                   func.left(Report.input['message'].astext, 400).label('message'),
                   func.coalesce(Report.result['steps'][0]['input']['path'].astext,
                                 Report.input['payload']['path'].astext).label('path')]
        for index in range(3):
            columns.append(func.coalesce(first['data']['findings'][index]['location']['file_path'].astext,
                           Report.result['data']['findings'][index]['location']['file_path'].astext).label(f'finding_path_{index}'))
        async with self.database.session() as db:
            rows = (await db.execute(select(*columns).where(*conditions).order_by(
                Report.created_at.desc(), Report.id).limit(21))).mappings().all()
        items = []
        for row in rows[:20]:
            items.append({'report_id': str(row['id']), 'repo_id': str(row['repo_id']) if row['repo_id'] else None,
                          'status': row['status'], 'created_at': row['created_at'].isoformat(),
                          'task_type': row['task_type'], 'message': row['message'],
                          'paths': list(dict.fromkeys(path for path in [row['path'],
                              *(row[f'finding_path_{index}'] for index in range(3))] if path))})
        return {'items': items, 'has_more': len(rows) > 20}

    async def get_history(self, report_id, user_id, session_id, exclude_report_id):
        async with self.database.session() as db:
            row = await db.scalar(select(Report).where(Report.id == report_id, Report.user_id == user_id,
                Report.session_id == session_id, Report.id != exclude_report_id, Report.status != 'processing'))
            if row is None:
                raise HTTPException(404)
            return {**public_report(row), 'repo_id': str(row.repo_id) if row.repo_id else None}

    async def prepare_agent_input(self, report_id, user_id, session_id, task_type, payload):
        """Persist only this processing task's resolved input before existing MCP checks."""
        if task_type not in _AGENT_TASKS:
            raise ValueError('Only a single professional task can record resolved input.')
        repo_id = UUID(payload['repo_id']) if payload.get('repo_id') else None
        if payload.get('session_id') not in (None, str(session_id)):
            raise ValueError('Resolved input session mismatch.')
        async with self.database.session() as db:
            row = await db.scalar(select(Report).where(Report.id == report_id, Report.user_id == user_id,
                Report.session_id == session_id, Report.status == 'processing').with_for_update())
            workflow = row is not None and row.input.get('task_type') == 'review_then_test'
            if row is None or row.input.get('task_type') not in ('auto', task_type, 'review_then_test'):
                raise HTTPException(409)
            if workflow and task_type != 'test_gen' and not row.input.get('repository_snapshot'):
                raise HTTPException(409)
            if row.repo_id not in (None, repo_id):
                raise HTTPException(409)
            if repo_id is not None:
                owned = await db.scalar(select(Repository.id).where(Repository.id == repo_id, readable_repository_condition(user_id, self.settings or get_settings())))
                if owned is None:
                    raise HTTPException(404)
                raw = await db.scalar(select(Repository.source_metadata).where(
                    Repository.id == repo_id, readable_repository_condition(user_id, self.settings or get_settings())))
                if isinstance(raw, dict) and raw.get('source_kind') == 'user_workcopy':
                    from backend.agents.contracts import RepositorySnapshot
                    binding = RepositorySnapshot.model_validate(row.input.get('repository_snapshot'))
                    expected = payload.get('context_commit') if task_type == 'code_review' else payload.get('commit')
                    if binding.repository_id != repo_id or expected != binding.commit:
                        raise HTTPException(409, '工作副本任务的正式版本不一致，请重新提交。')
                else:
                    enforce_repository_scope(raw)
            original = row.input.get('submitted', row.input)
            resolved = {**row.input['payload'], task_type: payload} if workflow else payload
            row.input = safe_json({**row.input, 'submitted': original, 'payload': resolved,
                                   'repo_id': str(repo_id) if repo_id else None})
            row.repo_id = repo_id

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
            snapshot = await self.store.create(request, user_id, report_id)  # Commit before scheduling.
            task = asyncio.create_task(self.run(report_id, request, user_id, snapshot=snapshot) if snapshot
                                       else self.run(report_id, request, user_id))
            self.tasks[task] = (report_id, user_id)
            task.add_done_callback(lambda completed: self.tasks.pop(completed, None))
            return {'report_id': str(report_id), 'status': 'processing',
                    'events_url': f'/api/v1/reports/{report_id}/events',
                    'result_url': f'/api/v1/reports/{report_id}'}

    async def run(self, report_id, request, user_id, snapshot=None):
        async def emit(event, data):
            self.bus.publish(report_id, event, data)
        async def candidates(task_type):
            return await self.store.history_candidates(user_id, request.session_id, report_id, task_type)
        async def read_history(identity):
            return await self.store.get_history(identity, user_id, request.session_id, report_id)
        async def record_input(task_type, payload):
            await self.store.prepare_agent_input(report_id, user_id, request.session_id, task_type, payload)
        try:
            async with self.execution_lock:
                await emit('progress', {'stage': 'started', 'status': 'processing'})
                context = ExecutionContext(user_id=user_id, session_id=request.session_id,
                                           request_id=report_id, emit=emit, use_mcp=True,
                                           report_candidates=candidates, read_report=read_history,
                                           record_task_input=record_input, repository_snapshot=snapshot)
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
            with request_id_context(str(report_id)):
                logger.error('report.execution_failed', error_type=type(exc).__name__, error=exc, exc_info=True)
            await self._failed(report_id, user_id, 'TASK_FAILED', 'Task could not complete.')

    async def _failed(self, report_id, user_id, code, message, status='failed'):
        saved = False
        try:
            await self.store.finish(report_id, user_id, status, code=code, message=message)
            saved = True
        except Exception as exc:
            with request_id_context(str(report_id)):
                logger.error('report.persistence_failed', error_type=type(exc).__name__, error=exc, exc_info=True)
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
