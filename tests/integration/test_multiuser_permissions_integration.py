"""Real TCP/MCP/Git/PostgreSQL/Docker; all fixture rows stay in one rolled-back transaction.

Connection adapters only borrow the live transaction across async API and sync Git
entry points. SQL, row ownership, password/JWT verification and tools are not replaced.
No DDL, committed fixture users, Milvus writes, or existing service restarts.
"""
import asyncio
from contextlib import asynccontextmanager,contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine,insert,select,text,update
from sqlalchemy.orm import Session
import uvicorn

from backend.agents.contracts import ExecutionContext
from backend.agents.test_gen.state import TestGenInput as GenerationInput
from backend.config import PROJECT_ROOT,get_settings
from backend.core.auth import hash_password
from backend.core import test_context
from backend.core.repo_access import GitRepository,RepositoryCatalog,RepositoryError
from backend.core.reports import ReportStore,ReportService
from backend.db.models import User,Repository,Report
from backend.main import create_app
from backend.mcp import dev_tools_server
from backend.mcp.client import call_mcp_tool
from scripts.prepare_demo_repository import prepare_demo_repository

pytestmark=pytest.mark.integration
PASSWORD='isolated-permission-password-20261204'
CODE='''import pytest
from accounts import normalize_username

def test_normal():
    assert normalize_username(' Alice ') == 'alice'

def test_empty():
    assert normalize_username('') == ''

def test_invalid():
    with pytest.raises(AttributeError):
        normalize_username(None)
'''


def snapshot(connection):
    return {name:hashlib.sha256('\n'.join(connection.scalars(text(
        'SELECT to_jsonb(t)::text FROM public.'+name+' t ORDER BY to_jsonb(t)::text'))).encode()).hexdigest()
        for name in ('users','repositories','reports','knowledge_sources')}


class BorrowedEngine:
    """Keep Catalog's real SQL and savepoint commits inside the fixture transaction."""
    def __init__(self,connection,lock):self.connection,self.lock=connection,lock

    @contextmanager
    def connect(self):
        with self.lock:
            connection=self.connection
            class Scope:
                def __init__(self):self.transaction=connection.begin_nested()
                def execute(self,*args,**kwargs):return connection.execute(*args,**kwargs)
                def scalar(self,*args,**kwargs):return connection.scalar(*args,**kwargs)
                def commit(self):
                    self.transaction.commit();self.transaction=connection.begin_nested()
                def rollback(self):
                    self.transaction.rollback();self.transaction=connection.begin_nested()
            scope=Scope()
            try:yield scope
            finally:scope.transaction.rollback()

    def dispose(self):pass  # The fixture owns the real connection and final rollback.


class TransactionDatabase:
    """Async interface over real ORM queries; no canned query results."""
    def __init__(self,connection,lock):self.connection,self.lock=connection,lock

    @asynccontextmanager
    async def session(self):
        with self.lock,Session(bind=self.connection,expire_on_commit=False,
                              join_transaction_mode='create_savepoint') as session:
            class Queries:
                async def scalar(self,*args,**kwargs):return session.scalar(*args,**kwargs)
                async def scalars(self,*args,**kwargs):return session.scalars(*args,**kwargs)
                async def get(self,*args,**kwargs):return session.get(*args,**kwargs)
                async def execute(self,*args,**kwargs):return session.execute(*args,**kwargs)
                def add(self,*args,**kwargs):return session.add(*args,**kwargs)
            try:
                yield Queries()
                session.commit()
            except BaseException:
                session.rollback();raise

    async def aclose(self):pass


@pytest.mark.asyncio
async def test_two_users_real_tcp_permissions(tmp_path,monkeypatch):
    if os.environ.get('DEVAGENT_RUN_MULTIUSER_TESTS')!='1':
        pytest.skip('Opt in to transaction-only live permission acceptance.')
    output=Path(os.environ.get('DEVAGENT_MULTIUSER_RESULT_PATH',
        PROJECT_ROOT/'docs/multiuser_permissions_20261204/real_tcp.json')).resolve()
    if output.exists() or not output.is_relative_to(PROJECT_ROOT/'docs/multiuser_permissions_20261204'):
        raise ValueError('Choose a new result path in this acceptance directory.')
    password=os.environ.get('DEVAGENT_TEST_OWNER_PASSWORD')
    if not password:
        # Existing local owner credential is consumed in memory; never print or persist it.
        password=subprocess.run(['docker','exec','edu_agent_postgres','printenv','POSTGRES_PASSWORD'],
            check=True,capture_output=True,text=True,timeout=15).stdout.strip()
    settings=get_settings().model_copy(update={'repo_allowed_roots':(tmp_path/'repos',),
        'jwt_secret_key':SecretStr('isolated-jwt-'+uuid4().hex),
        'mcp_api_key':SecretStr('isolated-mcp-'+uuid4().hex),'deepseek_api_key':None})
    engine=create_engine(settings.database_url.set(drivername='postgresql+psycopg',username='eduagent_user',password=password),
                         echo=False,hide_parameters=True)
    record={'transport':'real loopback TCP / official MCP SDK','database':'real PostgreSQL; uncommitted fixture + savepoints + final rollback',
            'models':'not called; permission acceptance, not model quality','checks':[],'cleanup':'pending'}
    def passed(name):record['checks'].append(name)
    lock=threading.RLock();server=None;serving=None;listener=None
    try:
        with engine.connect() as connection:
            before=snapshot(connection);connection.rollback()
            outer=connection.begin()
            try:
                users=[uuid4(),uuid4()];repos=[uuid4(),uuid4()];reports=[uuid4(),uuid4()];session_id=uuid4()
                names=['permission_'+u.hex for u in users]
                root=prepare_demo_repository(tmp_path/'repos')
                second=tmp_path/'repos'/'second-fixture'
                shutil.copytree(root,second)  # Only synthetic test files; no user's repository is copied.
                roots=[root,second];commit=GitRepository(root,settings.repo_allowed_roots).clean_head()
                assert GitRepository(second,settings.repo_allowed_roots).clean_head()==commit
                record.update(shared_commit=commit,users=[str(u) for u in users],repositories=[str(r) for r in repos],
                              reports=[str(r) for r in reports],same_session_id=str(session_id))
                for i in range(2):
                    connection.execute(insert(User).values(id=users[i],username=names[i],password_hash=hash_password(PASSWORD)))
                    connection.execute(insert(Repository).values(id=repos[i],owner_id=users[i],alias='isolated-'+str(i),root_path=str(roots[i])))
                    connection.execute(insert(Report).values(id=reports[i],user_id=users[i],repo_id=repos[i],session_id=session_id,
                        task_type='test_gen',status='processing',input={'task_type':'test_gen','repo_id':str(repos[i]),
                        'payload':{'commit':commit,'path':'accounts.py','expected_behavior':'Normalize names.'}}))
                # Real application-role SQL, with outer fixture changes invisible to normal service connections.
                connection.execute(text('SET LOCAL ROLE devagent_user'))
                def set_active(user_id,active):
                    assert user_id in users
                    with lock:
                        connection.execute(text('SET LOCAL ROLE eduagent_user'))
                        try:connection.execute(update(User).where(User.id==user_id).values(is_active=active))
                        finally:connection.execute(text('SET LOCAL ROLE devagent_user'))
                borrowed=BorrowedEngine(connection,lock)
                database=TransactionDatabase(connection,lock)
                def catalog(config):return RepositoryCatalog(config,engine=borrowed)
                monkeypatch.setattr(dev_tools_server,'RepositoryCatalog',catalog)
                monkeypatch.setattr(test_context,'RepositoryCatalog',catalog)
                monkeypatch.setattr(test_context,'get_settings',lambda:settings)
                monkeypatch.setattr(test_context,'ARTIFACT_ROOT',tmp_path/'artifacts')
                app=create_app(settings);app.state.database=database
                service=ReportService(ReportStore(database));service.initialized=True  # Never recover unrelated reports.
                app.state.report_service=service
                listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(128)
                port=listener.getsockname()[1];record['temporary_port']=port
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',access_log=False))
                serving=asyncio.create_task(server.serve(sockets=[listener]))
                async def ready():
                    while not server.started:
                        if serving.done():await serving;raise RuntimeError('Test server failed to start.')
                        await asyncio.sleep(.01)
                await asyncio.wait_for(ready(),15)
                contexts=[ExecutionContext(user_id=users[i],session_id=session_id,request_id=reports[i]) for i in range(2)]
                def factory(**kwargs):return httpx.AsyncClient(**kwargs,trust_env=False)
                # Only override the isolated client's MCP URL, never production Settings/config files.
                def client_factory(**kwargs):
                    return factory(**kwargs)
                async def tool(name,args,context,agent='repo_qa'):
                    # call_mcp_tool derives its endpoint from app_port.
                    return await call_mcp_tool(name,args,settings=settings.model_copy(update={'app_port':port}),
                        context=context,agent_type=agent,httpx_client_factory=client_factory)
                async def denied(name,args,context,agent='repo_qa'):
                    headers={'Authorization':'Bearer '+settings.mcp_api_key.get_secret_value(),
                        'X-DevAgent-User':str(context.user_id),'X-DevAgent-Session':str(context.session_id),
                        'X-DevAgent-Request':str(context.request_id),'X-DevAgent-Agent':agent}
                    async with httpx.AsyncClient(headers=headers,trust_env=False,timeout=30) as transport:
                        async with streamable_http_client(f'http://127.0.0.1:{port}/mcp/dev-tools/mcp',http_client=transport) as (read,write,_):
                            async with ClientSession(read,write) as session:
                                await session.initialize()
                                response=await session.call_tool(name,args)
                    message=' '.join(c.text for c in response.content if hasattr(c,'text'))
                    assert response.isError
                    code=next((c for c in ('CONTEXT_DENIED','REPOSITORY_NOT_FOUND','EXECUTION_DENIED') if c in message),None)
                    assert code is not None,message
                    record.setdefault('tool_denials',[]).append({'tool':name,'code':code})
                async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=30) as http:
                    tokens=[]
                    for i in range(2):
                        login=await http.post('/api/v1/auth/login',json={'username':names[i],'password':PASSWORD})
                        assert login.status_code==200;tokens.append(login.json()['access_token'])
                    passed('two real password logins and JWT identities')
                    spoofed=await http.post('/api/v1/unified/chat',headers={'Authorization':'Bearer '+tokens[0]},
                        json={'task_type':'code_review','session_id':str(session_id),'user_id':str(users[1]),'payload':{}})
                    assert spoofed.status_code==422
                    passed('public task payload cannot override JWT user_id')
                    for i in range(2):
                        headers={'Authorization':'Bearer '+tokens[i],'X-DevAgent-User':str(users[1-i])}
                        listing=await http.get('/api/v1/repositories',headers=headers)
                        assert listing.status_code==200 and [r['id'] for r in listing.json()['items']]==[str(repos[i])]
                        args={'repo_id':str(repos[i]),'commit':commit,'path':'accounts.py','end_line':14}
                        value=await tool('read_file',args,contexts[i]);assert value.source.repository==repos[i]
                        result=await tool('search_code',{'repo_id':str(repos[i]),'commit':commit,'query':'def create'},contexts[i])
                        assert result.items and all(r.source.repository==repos[i] for r in result.items)
                        own=await http.get(f'/api/v1/repositories/{repos[i]}/source',params={'commit':commit,'path':'accounts.py','end_line':1},headers=headers)
                        foreign=await http.get(f'/api/v1/repositories/{repos[1-i]}/source',params={'commit':commit,'path':'accounts.py','end_line':1},headers=headers)
                        assert own.status_code==200 and foreign.status_code==404
                        await denied('read_file',{**args,'repo_id':str(repos[1-i])},contexts[i])
                        # Even a forged own-report row cannot override the Catalog's owner filter.
                        connection.execute(update(Report).where(Report.id==reports[i]).values(repo_id=repos[1-i]))
                        await denied('read_file',{**args,'repo_id':str(repos[1-i])},contexts[i])
                        connection.execute(update(Report).where(Report.id==reports[i]).values(repo_id=repos[i]))
                        passed(f'user {i+1}: own list/read/search, foreign source denied with identical commit and forged report binding')
                    for field in ('user_id','session_id','request_id'):
                        await denied('read_file',{'repo_id':str(repos[0]),'commit':commit,'path':'accounts.py','end_line':1},
                            contexts[0].model_copy(update={field:users[1] if field=='user_id' else uuid4()}))
                    passed('forged user / session / report context denied')
                    set_active(users[1],False)
                    await denied('read_file',{'repo_id':str(repos[1]),'commit':commit,'path':'accounts.py','end_line':1},contexts[1])
                    assert (await http.get('/api/v1/auth/me',headers={'Authorization':'Bearer '+tokens[1]})).status_code==401
                    set_active(users[1],True)
                    await denied('read_file',{'repo_id':str(repos[0]),'commit':commit,'path':'accounts.py','end_line':1},contexts[0].model_copy(update={'user_id':uuid4()}))
                    passed('active state rechecked, inactive and unknown users denied')
                    rpc={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'read_file','arguments':{
                        'repo_id':str(repos[0]),'commit':commit,'path':'accounts.py','end_line':1}}}
                    headers={'Authorization':'Bearer '+settings.mcp_api_key.get_secret_value(),'Accept':'application/json, text/event-stream'}
                    assert (await http.post('/mcp/dev-tools/mcp',json=rpc,headers=headers)).status_code==403
                    headers.update({'X-DevAgent-User':str(users[0]),'X-DevAgent-Session':str(session_id),
                        'X-DevAgent-Request':str(reports[0]),'X-DevAgent-Agent':'repo_qa'})
                    rpc['params']['arguments']['user_id']=str(users[1])
                    assert (await http.post('/mcp/dev-tools/mcp',json=rpc,headers=headers)).status_code==422
                    headers['Authorization']='Bearer '+tokens[0]
                    assert (await http.post('/mcp/dev-tools/mcp',json=rpc,headers=headers)).status_code==401
                    passed('missing trusted context / payload user_id / user JWT as service key denied')
                    executions=[]
                    for i in range(2):
                        request=GenerationInput(repo_id=repos[i],session_id=session_id,commit=commit,path='accounts.py',expected_behavior='Normalize names.')
                        target=await asyncio.to_thread(test_context.load_target,request,contexts[i])
                        artifact=await asyncio.to_thread(test_context.save_artifact,request,contexts[i],target,CODE)
                        connection.execute(update(Report).where(Report.id==reports[i]).values(result={
                            'task_type':'test_gen','data':{'artifact':artifact}}))
                        run=await tool('run_pytest',{'report_id':str(reports[i])},contexts[i],'test_gen')
                        assert run.execution_status=='passed' and run.counts.passed==3
                        executions.append(run.model_dump(mode='json'))
                        headers={'Authorization':'Bearer '+tokens[i]}
                        assert (await http.get(f'/api/v1/reports/{reports[i]}',headers=headers)).status_code==200
                        assert (await http.get(f'/api/v1/reports/{reports[1-i]}',headers=headers)).status_code==404
                        assert (await http.get(f'/api/v1/reports/{reports[i]}/artifact',headers=headers)).status_code==200
                        assert (await http.get(f'/api/v1/reports/{reports[1-i]}/artifact',headers=headers)).status_code==404
                        assert (await http.get(f'/api/v1/reports/{reports[1-i]}/events',headers=headers)).status_code==404
                        with pytest.raises(ValueError,match='current report'):
                            await tool('run_pytest',{'report_id':str(reports[1-i])},contexts[i],'test_gen')
                        await denied('run_pytest',{'report_id':str(reports[1-i])},
                            contexts[i].model_copy(update={'request_id':reports[1-i]}),'test_gen')
                        with pytest.raises(RepositoryError,match='Artifact does not belong'):
                            await asyncio.to_thread(test_context.verified_artifact,reports[i],contexts[i].model_copy(update={'user_id':users[1-i]}),'python311-basic')
                        passed(f'user {i+1}: real Docker 3 passed, own report/artifact allowed, foreign report/artifact/SSE/execution denied')
                    record['executions']=executions
                    for i in range(2):
                        foreign=repos[1-i]
                        with pytest.raises(RepositoryError):
                            with catalog(settings).locked(foreign,users[i]):pass
                        from backend.core.knowledge_base import index_repository
                        with pytest.raises(RepositoryError):
                            await asyncio.to_thread(index_repository,foreign,users[i],catalog(settings),None)
                        with pytest.raises(HTTPException) as error:
                            await service.store.prepare_agent_input(reports[i],users[i],session_id,'test_gen',{
                                'repo_id':str(foreign),'commit':commit,'path':'accounts.py','expected_behavior':'No cross-owner history execution.'})
                        assert error.value.status_code==409
                    passed('Catalog/index authorization boundary and historical Report execution reject foreign repository')
                    # One user's terminal history must not become another's, even with identical session IDs.
                    from datetime import datetime,timezone
                    connection.execute(update(Report).where(Report.id.in_(reports)).values(status='done',finished_at=datetime.now(timezone.utc)))
                    for i in range(2):
                        with pytest.raises(HTTPException) as error:await service.store.get_history(reports[1-i],users[i],session_id,uuid4())
                        assert error.value.status_code==404
                        history=await service.store.history_candidates(users[i],session_id,uuid4())
                        assert [r['report_id'] for r in history['items']]==[str(reports[i])]
                    passed('same-session historical reports isolated by user')
                    # Existing single-user state still works without choosing a global demo identity.
                    set_active(users[1],False)
                    connection.execute(update(Report).where(Report.id==reports[0]).values(status='processing',finished_at=None))
                    result=await tool('read_file',{'repo_id':str(repos[0]),'commit':commit,'path':'accounts.py','end_line':1},contexts[0])
                    assert result.source.repository==repos[0]
                    passed('single active fixture user continues through the same context-based path')
                record['status']='passed'
            finally:
                try:
                    if server is not None:server.should_exit=True
                    if serving is not None:await asyncio.wait_for(serving,20)
                finally:
                    if listener is not None:listener.close()
                    outer.rollback()
                    after=snapshot(connection);connection.rollback()
                    record['protected_table_hashes_unchanged']=before==after
                    record['before_hashes']=before;record['after_hashes']=after
                    record['cleanup']='outer transaction rolled back; temporary TCP listener stopped; synthetic files owned by pytest tmp_path'
                    assert before==after
    except BaseException as exc:
        record.update(status='failed',error_type=type(exc).__name__)
        raise
    finally:
        engine.dispose()
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
