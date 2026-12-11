"""FastMCP registration and gateway for DevAgent's local developer tools."""
import asyncio
import hmac
import json
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import select
from starlette.responses import JSONResponse

from backend.agents.contracts import CommitSHA, ContractModel, ExecutionContext, RelativePath, SourceRef, Text
from backend.agents.test_gen.state import ExecutionResult
from backend.core.code_loader import chunk_source, make_chunk
from backend.core.exceptions import DevAgentBaseError
from backend.core.repo_access import GitRepository, source_repository, RepositoryCatalog, failure
from backend.db.models import Report, User, Repository


class ReadFile(ContractModel):
    repo_id: UUID
    commit: CommitSHA
    path: RelativePath
    start_line: int = Field(default=1, ge=1, strict=True)
    end_line: int = Field(ge=1, strict=True)

    @model_validator(mode='after')
    def bounded_range(self):
        if not 0 <= self.end_line - self.start_line < 300:
            raise ValueError('Read at most 300 ordered lines.')
        return self


class SearchCode(ContractModel):
    repo_id: UUID
    commit: CommitSHA
    query: Annotated[Text, StringConstraints(max_length=1000)]
    path_prefix: RelativePath | None = None
    limit: int = Field(default=10, ge=1, le=20, strict=True)


class RunPytest(ContractModel):
    report_id: UUID
    profile: Literal['python311-basic'] = 'python311-basic'


TOOLS = {'read_file': ReadFile, 'search_code': SearchCode, 'run_pytest': RunPytest}
AGENT_TOOLS = {'code_review': {'read_file', 'search_code'}, 'repo_qa': {'read_file', 'search_code'},
               'bug_locator': {'read_file', 'search_code'}, 'test_gen': {'read_file', 'run_pytest'}}
_caller = ContextVar('mcp_trusted_caller', default=None)


class FileResult(ContractModel):
    content: str
    source: SourceRef
    truncated: bool


class SearchHit(ContractModel):
    content: str
    source: SourceRef


class SearchResult(ContractModel):
    items: list[SearchHit] = Field(max_length=20)
    truncated: bool


class MCPAuthMiddleware:
    """Validate the MCP key in constant time and preserve request bodies for downstream handling."""
    def __init__(self, app, settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope.get('headers', []))
        auth = headers.get(b'authorization', b'').decode('latin-1')
        scheme, _, key = auth.partition(' ')
        expected = self.settings().mcp_api_key.get_secret_value()
        async def reject(status, code):
            await JSONResponse({'error': {'code': code, 'message': 'MCP request rejected.'}}, status_code=status)(scope, receive, send)
        if scheme.lower() != 'bearer' or not hmac.compare_digest(key.encode(), expected.encode()):
            return await reject(401, 'UNAUTHENTICATED')
        caller = None
        if any(key.startswith(b'x-devagent-') for key in headers):
            try:
                agent = headers[b'x-devagent-agent'].decode()
                if agent not in AGENT_TOOLS:
                    raise ValueError()
                caller = (ExecutionContext(user_id=headers[b'x-devagent-user'].decode(),
                    session_id=headers[b'x-devagent-session'].decode(), request_id=headers[b'x-devagent-request'].decode()), agent)
            except (KeyError, ValueError):
                return await reject(403, 'CONTEXT_DENIED')
        if scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        chunks, size = [], 0
        while True:
            packet = await receive()
            if packet['type'] == 'http.disconnect':
                return
            chunk = packet.get('body', b'')
            size += len(chunk)
            if size > 1024 * 1024:
                return await reject(413, 'INPUT_TOO_LARGE')
            chunks.append(chunk)
            if not packet.get('more_body'):
                break
        body = b''.join(chunks)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                return await reject(400, 'INVALID_INPUT')
            if payload.get('method') == 'tools/call':
                if caller is None:
                    return await reject(403, 'CONTEXT_REQUIRED')
                params = payload.get('params', {})
                name = params.get('name') if isinstance(params, dict) else None
                if name not in TOOLS:
                    return await reject(403, 'TOOL_DENIED')
                if caller and name not in AGENT_TOOLS[caller[1]]:
                    return await reject(403, 'TOOL_DENIED')
                TOOLS[name].model_validate(params.get('arguments', {}))
        except (ValueError, TypeError, ValidationError):
            return await reject(422, 'INVALID_INPUT')
        replayed = False
        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()
        token = _caller.set(caller)
        try:
            await self.app(scope, replay, send)
        finally:
            _caller.reset(token)


def read_local(settings, user_id, request):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.read_locked(request.repo_id, user_id) as session:
            git = source_repository(session.record,settings,request.commit,legacy_git=GitRepository)
            git.clean_head()
            files = git.files(request.commit)
            if request.path not in files:
                raise failure('PATH_DENIED', 'Requested file is not an allowed committed source.')
            lines = git.read_blob(files[request.path]).split('\n')
            if request.end_line > len(lines):
                raise failure('LINE_RANGE', 'Requested range exceeds committed file.')
            content = '\n'.join(lines[request.start_line - 1:request.end_line])
            if len(content.encode()) > 32768:
                raise failure('OUTPUT_LIMIT', 'Select fewer lines; output exceeds 32 KiB.')
            source = make_chunk(request.repo_id, request.commit, request.path, '<range>',
                                request.start_line, request.end_line, content).source
            result = {'content': content, 'source': source.model_dump(mode='json'), 'truncated': False}
            if len(json.dumps(result, ensure_ascii=False).encode()) > 32768:
                raise failure('OUTPUT_LIMIT', 'Select fewer lines; structured output exceeds 32 KiB.')
            return result
    finally:
        catalog.close()


def search_local(settings, user_id, request):
    catalog = RepositoryCatalog(settings)
    try:
        with catalog.read_locked(request.repo_id, user_id) as session:
            git = source_repository(session.record,settings,request.commit,legacy_git=GitRepository)
            git.clean_head()
            hits, total = [], 0
            for path, blob in git.files(request.commit).items():
                if request.path_prefix and not (path == request.path_prefix or path.startswith(request.path_prefix + '/')):
                    continue
                content = git.read_blob(blob)
                total += len(content.encode())
                if total > 8 * 1024 * 1024:
                    raise failure('SEARCH_LIMIT', 'Search source exceeds 8 MiB.')
                chunks, _ = chunk_source(request.repo_id, request.commit, path, content)
                for chunk in chunks:
                    if request.query not in chunk.content:
                        continue
                    item = {'content': chunk.content, 'source': chunk.source.model_dump(mode='json')}
                    if len(json.dumps({'items': [*hits, item], 'truncated': True}, ensure_ascii=False).encode()) > 32768:
                        return {'items': hits, 'truncated': True}
                    hits.append(item)
                    if len(hits) == request.limit:
                        return {'items': hits, 'truncated': True}
            return {'items': hits, 'truncated': False}
    finally:
        catalog.close()


def create_dev_tools_server(settings, database):
    """Getters defer app configuration and pools until lifespan/request time."""
    mcp = FastMCP('DevAgent-LocalTools', stateless_http=True, json_response=True)
    runner_lock = asyncio.Lock()

    async def identity(repo_id=None, commit=None):
        caller = _caller.get()
        if caller is None:
            raise ToolError('CONTEXT_REQUIRED: a trusted execution context is required.')
        context = caller[0]
        async with database().session() as db:
            user_id = await db.scalar(select(User.id).where(User.id == context.user_id, User.is_active.is_(True)))
            if user_id is None:
                raise ToolError('CONTEXT_DENIED: current user is unavailable.')
            conditions = [Report.id == context.request_id, Report.user_id == user_id,
                          Report.session_id == context.session_id, Report.status == 'processing']
            if repo_id is not None:
                conditions.append(Report.repo_id == repo_id)
            if await db.scalar(select(Report.id).where(*conditions)) is None:
                raise ToolError('CONTEXT_DENIED: current report/session/repository does not match.')
            if commit is not None:
                saved = await db.scalar(select(Report.input).where(*conditions))
                if isinstance(saved, dict) and saved.get('repository_snapshot'):
                    from backend.agents.contracts import RepositorySnapshot
                    binding = RepositorySnapshot.model_validate(saved['repository_snapshot'])
                    if binding.repository_id != repo_id or binding.commit != commit:
                        raise ToolError('CONTEXT_DENIED: tool Commit differs from the saved task snapshot.')
                elif repo_id is not None:
                    metadata = await db.scalar(select(Repository.source_metadata).where(Repository.id == repo_id))
                    if isinstance(metadata, dict) and metadata.get('source_kind') == 'user_workcopy':
                        raise ToolError('CONTEXT_DENIED: workcopy report has no trusted saved version.')
            return user_id

    async def guarded(action):
        try:
            return await action()
        except ToolError:
            raise
        except DevAgentBaseError as exc:
            raise ToolError(f'{exc.code}: local tool could not complete.') from None
        except Exception:
            raise ToolError('LOCAL_TOOL_FAILED: local tool could not complete.') from None

    @mcp.tool()
    async def read_file(repo_id: UUID, commit: CommitSHA, path: RelativePath,
                        end_line: int, start_line: int = 1) -> FileResult:
        """Read a bounded range of an authorized fixed Git commit; no host path access."""
        async def action():
            request = ReadFile(repo_id=repo_id, commit=commit, path=path, start_line=start_line, end_line=end_line)
            return await asyncio.to_thread(read_local, settings(), await identity(request.repo_id, request.commit), request)
        return await guarded(action)

    @mcp.tool()
    async def search_code(repo_id: UUID, commit: CommitSHA, query: str,
                          path_prefix: str | None = None, limit: int = 10) -> SearchResult:
        """Literal search of authorized committed Python/Markdown chunks with source locations."""
        async def action():
            request = SearchCode(repo_id=repo_id, commit=commit, query=query, path_prefix=path_prefix, limit=limit)
            return await asyncio.to_thread(search_local, settings(), await identity(request.repo_id, request.commit), request)
        return await guarded(action)

    @mcp.tool()
    async def run_pytest(report_id: UUID, profile: str = 'python311-basic') -> ExecutionResult:
        """Execute one authorized processing Test Gen report in the fixed Docker sandbox."""
        async def action():
            request = RunPytest(report_id=report_id, profile=profile)
            user_id = await identity()
            if runner_lock.locked():
                raise ToolError('RUNNER_BUSY: one pytest execution is allowed.')
            async with runner_lock:
                async with database().session() as db:
                    row = await db.scalar(select(Report).where(Report.id == request.report_id,
                        Report.user_id == user_id, Report.status == 'processing'))
                    if row is None:
                        raise ToolError('EXECUTION_DENIED: report is unavailable for execution.')
                    context = ExecutionContext(user_id=user_id, session_id=row.session_id, request_id=row.id,
                        repository_snapshot=row.input.get('repository_snapshot'))
                    caller = _caller.get()
                    if caller and (caller[1] != 'test_gen' or caller[0].request_id != row.id or caller[0].session_id != row.session_id):
                        raise ToolError('CONTEXT_DENIED: current test execution context does not match the report.')
                    target = row.input.get('payload', row.input)
                    if row.task_type == 'auto' and caller and row.input.get('task_type') == 'review_then_test':
                        target = target.get('test_gen', {})
                    elif row.task_type != 'test_gen' and not (row.task_type == 'auto' and caller and row.input.get('task_type') == 'auto'):
                        raise ToolError('EXECUTION_DENIED: report does not authorize Test Gen.')
                    from backend.agents.test_gen.state import TestGenInput
                    if target.get('repo_id') not in (None, str(row.repo_id)):
                        raise ToolError('CONTEXT_DENIED: test repository does not match the report.')
                    target = TestGenInput.model_validate({**target, 'repo_id': str(row.repo_id)})
                    if target.session_id is not None and target.session_id != row.session_id:
                        raise ToolError('CONTEXT_DENIED: test session does not match the report.')
                    repository, commit = row.repo_id, target.commit
                    if context.repository_snapshot and (context.repository_snapshot.repository_id != repository
                            or context.repository_snapshot.commit != commit):
                        raise ToolError('CONTEXT_DENIED: test version differs from the saved task snapshot.')
                from backend.core.test_context import verified_artifact
                from backend.core.test_runner import run_pytest as execute
                def invoke(cancel):
                    _, manifest = verified_artifact(request.report_id, context, request.profile)
                    if str(repository) != manifest['repository'] or commit != manifest['commit']:
                        raise failure('EXECUTION_DENIED', 'Report and artifact snapshot must match.')
                    return execute(request.report_id, context=context, profile=request.profile, cancel=cancel)
                cancel = threading.Event()
                job = asyncio.create_task(asyncio.to_thread(invoke, cancel))
                try:
                    result = await asyncio.shield(job)
                except asyncio.CancelledError:
                    cancel.set()
                    await asyncio.gather(job, return_exceptions=True)
                    raise
                return result.model_dump(mode='json')
        return await guarded(action)

    app = MCPAuthMiddleware(mcp.streamable_http_app(), settings)
    return mcp, app
