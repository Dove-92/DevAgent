"""Opt-in public GitHub HTTPS -> real TCP/JWT -> PG savepoints -> fixed source facts.

No Agent/model/index execution, DDL, committed test accounts or public knowledge writes.
"""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
from uuid import uuid4

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine,insert,select,text
import uvicorn

from backend.config import PROJECT_ROOT,get_settings
from backend.core.auth import hash_password
from backend.core import github_repository
from backend.core.repo_access import RepositoryCatalog,GitRepository
from backend.db.models import User,Repository
from backend.main import create_app
from backend.mcp import dev_tools_server
from tests.integration.test_multiuser_permissions_integration import BorrowedEngine,TransactionDatabase,snapshot

pytestmark=pytest.mark.integration


@pytest.mark.asyncio
async def test_public_github_intake_two_users(tmp_path,monkeypatch):
    if os.environ.get('DEVAGENT_RUN_GITHUB_INTAKE_TESTS')!='1':pytest.skip('Explicit live GitHub/PG/TCP opt-in required.')
    output=Path(os.environ.get('DEVAGENT_GITHUB_RESULT_PATH',PROJECT_ROOT/'docs/github_intake_20261204/real_tcp.json')).resolve()
    if output.exists() or not output.is_relative_to(PROJECT_ROOT/'docs/github_intake_20261204'):
        raise ValueError('Choose a new result file under the acceptance directory.')
    password=os.environ.get('DEVAGENT_TEST_OWNER_PASSWORD')
    if not password:
        password=subprocess.run(['docker','exec','edu_agent_postgres','printenv','POSTGRES_PASSWORD'],
            check=True,capture_output=True,text=True,timeout=15).stdout.strip()
    settings=get_settings().model_copy(update={'repo_allowed_roots':(tmp_path/'repositories',),
        'jwt_secret_key':SecretStr('intake-jwt-'+uuid4().hex),
        'mcp_api_key':SecretStr('intake-mcp-'+uuid4().hex),'deepseek_api_key':None})
    engine=create_engine(settings.database_url.set(drivername='postgresql+psycopg',username='eduagent_user',password=password),
                         echo=False,hide_parameters=True)
    record={'checks':[],'transport':'real TCP / anonymous Git HTTPS / actual PostgreSQL and Git',
        'source_url':'https://github.com/pallets/itsdangerous','scoring':'scope-v1, formal evidence-based four-dimensional assessment',
        'model_agent_index_calls':0,'cleanup':'pending'}
    listener=None;server=None;serving=None
    try:
        with engine.connect() as connection:
            before=snapshot(connection);connection.rollback();transaction=connection.begin()
            try:
                users=[uuid4(),uuid4()];names=['github_fixture_'+u.hex for u in users]
                fixture_password='github-intake-fixture-password-20261204'
                for user,name in zip(users,names):
                    connection.execute(insert(User).values(id=user,username=name,password_hash=hash_password(fixture_password)))
                connection.execute(text('SET LOCAL ROLE devagent_user'))
                lock=threading.RLock();borrowed=BorrowedEngine(connection,lock)
                def catalog(config):return RepositoryCatalog(config,engine=borrowed)
                monkeypatch.setattr(github_repository,'RepositoryCatalog',catalog)
                monkeypatch.setattr(dev_tools_server,'RepositoryCatalog',catalog)
                app=create_app(settings);app.state.database=TransactionDatabase(connection,lock)
                listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(128)
                port=listener.getsockname()[1];record['temporary_port']=port
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',access_log=False))
                serving=asyncio.create_task(server.serve(sockets=[listener]))
                async def ready():
                    while not server.started:
                        if serving.done():await serving;raise RuntimeError('Temporary intake server failed.')
                        await asyncio.sleep(.02)
                await asyncio.wait_for(ready(),15)
                repositories=[];roots=[];tokens=[]
                async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',timeout=110,trust_env=False) as client:
                    for name in names:
                        response=await client.post('/api/v1/auth/login',json={'username':name,'password':fixture_password})
                        assert response.status_code==200;tokens.append(response.json()['access_token'])
                    record['checks'].append('two real password logins')
                    headers={'Authorization':'Bearer '+tokens[0]}
                    for bad in ('https://example.com/a/b','https://127.0.0.1/a/b','https://github.com/a/b?x=1',
                                'https://user:secret@github.com/a/b','file:///tmp/source'):
                        response=await client.post('/api/v1/repositories/github',headers=headers,json={'source_url':bad})
                        assert response.status_code==422
                    for extra in ({'owner_id':str(users[1])},{'source_metadata':{'score':100}},{'root_path':'/other'}):
                        response=await client.post('/api/v1/repositories/github',headers=headers,
                            json={'source_url':record['source_url'],**extra})
                        assert response.status_code==422
                    record['checks'].append('invalid/non-GitHub/private target and client-owned metadata rejected before fetch')
                    for i in range(2):
                        headers={'Authorization':'Bearer '+tokens[i],'X-DevAgent-User':str(users[1-i])}
                        response=await client.post('/api/v1/repositories/github',headers=headers,
                            json={'source_url':record['source_url'],'alias':'public-intake-fixture'})
                        record.setdefault('intake_statuses',[]).append(response.status_code)
                        if response.status_code!=201:record['intake_error']=response.json()
                        assert response.status_code==201,response.text
                        data=response.json();repositories.append(data['id']);metadata=data['source_metadata']
                        assert data['source_url']==record['source_url'] and data['indexed_commit'] is None
                        assert data['index_status']=='not_indexed' and metadata['default_branch']
                        scoring=metadata['assessment']['scoring']
                        assert scoring['evidence_status']=='sufficient' and scoring['policy_version']=='scope-v1'
                        assert metadata['assessment']['score']==scoring['score']>=70 and metadata['assessment']['grade']=='high'
                        assert set(scoring['dimensions'])=={'D','T','P','A'}
                        assert metadata['assessment']['commit']==metadata['fetched_commit']
                        assert 'Python' in metadata['assessment']['stacks'] and 'general_dev' in metadata['assessment']['technical_directions']
                        for technology in metadata['assessment']['stacks']:
                            if technology not in ('Python','Shell'):
                                assert any(e['technology']==technology and e['basis'] in ('source_import','manifest_declaration')
                                    for e in metadata['assessment']['evidence'])
                        assert metadata['assessment']['sampled_paths'] and metadata['tree']
                        row=connection.execute(select(Repository.__table__).where(Repository.id==data['id'])).mappings().one()
                        assert row['owner_id']==users[i] and row['source_metadata']==metadata
                        root=Path(row['root_path']);roots.append(root)
                        git=GitRepository(root,settings.repo_allowed_roots)
                        assert git.clean_head()==metadata['fetched_commit']
                        # Verify one returned evidence excerpt/hash against the actual fixed source, not a model claim.
                        for evidence in metadata['assessment']['evidence'][:2]:
                            import hashlib
                            entries={entry['path']:entry for entry in metadata['tree']}
                            content=git.read_blob(entries[evidence['path']]['object_id'])
                            assert hashlib.sha256(content.encode()).hexdigest()==evidence['content_hash']
                            assert evidence['excerpt']==content.splitlines()[evidence['start_line']-1].strip()[:300]
                        actual=await client.get(f'/api/v1/repositories/{data["id"]}/intake',headers=headers)
                        assert actual.status_code==200 and actual.json()['source_metadata']==metadata
                        record.setdefault('repositories',[]).append(data)
                        record['checks'].append(f'user {i+1}: real public fetch, default branch, fixed HEAD, facts and owned registration')
                    assert repositories[0]!=repositories[1] and roots[0]!=roots[1]
                    record['same_remote_commit']=record['repositories'][0]['source_metadata']['fetched_commit']==record['repositories'][1]['source_metadata']['fetched_commit']
                    for i in range(2):
                        headers={'Authorization':'Bearer '+tokens[i]}
                        own=await client.get('/api/v1/repositories',headers=headers)
                        assert [r['id'] for r in own.json()['items']]==[repositories[i]]
                        assert (await client.get(f'/api/v1/repositories/{repositories[1-i]}/intake',headers=headers)).status_code==404
                        commit=record['repositories'][i]['source_metadata']['fetched_commit']
                        params={'commit':commit,'path':'src/itsdangerous/__init__.py','end_line':1}
                        assert (await client.get(f'/api/v1/repositories/{repositories[i]}/source',headers=headers,params=params)).status_code==200
                        assert (await client.get(f'/api/v1/repositories/{repositories[1-i]}/source',headers=headers,params=params)).status_code==404
                    record['checks'].append('same public URL has distinct per-user repository/cache; foreign metadata and source denied')
                    # Alias collision must not overwrite the registered snapshot or leave a new cache.
                    existing=set((settings.repo_allowed_roots[0]/'intake'/str(users[0])).iterdir())
                    response=await client.post('/api/v1/repositories/github',headers={'Authorization':'Bearer '+tokens[0]},
                        json={'source_url':record['source_url'],'alias':'public-intake-fixture'})
                    assert response.status_code==409
                    assert set((settings.repo_allowed_roots[0]/'intake'/str(users[0])).iterdir())==existing
                    assert all(root.exists() for root in roots)
                    record['checks'].append('duplicate alias denied, only failed new acquisition cleaned, accepted caches preserved')
                record['status']='passed'
            finally:
                try:
                    if server:server.should_exit=True
                    if serving:await asyncio.wait_for(serving,20)
                finally:
                    if listener:listener.close()
                    transaction.rollback()
                    after=snapshot(connection);connection.rollback()
                    record.update(before_hashes=before,after_hashes=after,protected_data_unchanged=before==after,
                        cleanup='outer PG transaction rolled back; only temporary TCP listener stopped; accepted snapshots retained in pytest tmp_path')
                    assert before==after
    except BaseException as exc:
        record.update(status='failed',error_type=type(exc).__name__);raise
    finally:
        engine.dispose();output.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
