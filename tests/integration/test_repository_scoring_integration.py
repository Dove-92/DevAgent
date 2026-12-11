"""Opt-in real public snapshots and rollback-only PostgreSQL/TCP admission checks."""
import asyncio
import copy
import hashlib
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
from sqlalchemy import create_engine, insert, select, text, update
import uvicorn

from backend.config import PROJECT_ROOT, get_settings
from backend.core.auth import hash_password
from backend.core.github_repository import acquire_snapshot
from backend.core.repo_access import RepositoryCatalog, GitRepository
from backend.core.repo_errors import RepositoryScopeRejected
from backend.core.repository_scoring import grade_score
from backend.core.reports import ReportStore, ReportService
from backend.db.models import User, Repository, Report
from backend.main import create_app
from backend.mcp import dev_tools_server
from tests.integration.test_multiuser_permissions_integration import BorrowedEngine, TransactionDatabase, snapshot

pytestmark = pytest.mark.integration
ACCEPTANCE_ROOT = PROJECT_ROOT / 'docs/repository_scoring_20261204'
OUTPUT = Path(os.environ.get('DEVAGENT_SCORING_RESULT_DIR', str(ACCEPTANCE_ROOT))).resolve()
SAMPLES = [('privacy', 'microsoft/SEAL'), ('python', 'pallets/itsdangerous'),
           ('mixed', 'data61/python-paillier'), ('nontechnical', 'RobertHardyRss/Cheesey-Poems'),
           ('incomplete', 'octocat/Hello-World')]


def opt_in():
    if os.environ.get('DEVAGENT_RUN_SCORING_TESTS') != '1':
        pytest.skip('Explicit real Git/PG/TCP acceptance opt-in required.')
    if not OUTPUT.is_relative_to(ACCEPTANCE_ROOT):
        raise ValueError('Keep receipts inside the scoring acceptance directory.')
    OUTPUT.mkdir(parents=True,exist_ok=True)


@pytest.mark.parametrize('kind,repository', SAMPLES)
def test_real_public_scoring(tmp_path, kind, repository):
    opt_in()
    recheck=os.environ.get('DEVAGENT_SCORING_RECHECK')=='1'
    target = OUTPUT / (kind + ('_recheck' if recheck else '') + '.json')
    if target.exists():
        raise ValueError('Keep earlier receipts; choose a new acceptance directory before rerunning.')
    settings = get_settings().model_copy(update={'repo_allowed_roots': (tmp_path / 'repositories',)})
    record = {'kind': kind, 'url': 'https://github.com/' + repository,
              'transport': 'real anonymous Git HTTPS, actual fixed blobs; no model or Agent execution'}
    try:
        if recheck:
            from backend.core.repository_assessment import GithubSourceMetadata,assess_repository
            original=json.loads((OUTPUT/(kind+'.json')).read_text(encoding='utf-8'))
            assert original['status']=='passed'
            root=Path(original['root']);metadata=GithubSourceMetadata.model_validate(original['metadata'])
            settings=settings.model_copy(update={'repo_allowed_roots':(root.parent.parent.parent,)})
            original_git=GitRepository(root,settings.repo_allowed_roots)
            metadata.assessment=assess_repository(metadata.fetched_commit,metadata.tree,original_git.read_blob)
            record['transport']='real original fixed Git snapshot re-read; no repeated network download'
        else:
            root, metadata = acquire_snapshot(settings, uuid4(), record['url'])
        git = GitRepository(root, settings.repo_allowed_roots)
        assert git.clean_head() == metadata.fetched_commit
        tree = {e.path: e for e in metadata.tree}
        for observation in metadata.assessment.observations:
            content = git.read_blob(tree[observation.path].object_id)
            assert hashlib.sha256(content.encode()).hexdigest() == observation.content_hash
        facts = metadata.assessment
        record.update(root=str(root),metadata=metadata.model_dump(mode='json'))
        assert facts.scoring.policy_version == 'scope-v1'
        if kind == 'python':
            assert facts.grade == 'high' and facts.score >= 70
        elif kind == 'nontechnical':
            assert facts.grade == 'low' and facts.score < 30
        elif kind == 'incomplete':
            assert facts.score is None and facts.scoring.evidence_status == 'insufficient'
        else:
            assert any(e.direction in ('privacy','secretflow') and e.basis != 'documentation_mention' for e in facts.evidence)
            if kind == 'mixed':
                example = 'examples/federated_learning_with_encryption.py'
                content = git.read_blob(tree[example].object_id)
                assert 'hospitals' in content and 'diabetes' in content
                record['industry_evidence'] = {'path': example, 'excerpt': content.splitlines()[1:5],
                                              'content_hash': hashlib.sha256(content.encode()).hexdigest()}
                assert facts.score is None or facts.score >= 30
        record.update(status='passed', root=str(root), metadata=metadata.model_dump(mode='json'))
    except BaseException as exc:
        record.update(status='failed', error_type=type(exc).__name__, error=str(exc)[:500])
        raise
    finally:
        target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')


@pytest.mark.asyncio
async def test_real_two_user_admission(monkeypatch):
    opt_in()
    recheck=os.environ.get('DEVAGENT_SCORING_RECHECK')=='1'
    target = OUTPUT / ('admission_tcp_recheck.json' if recheck else 'admission_tcp.json')
    if target.exists():
        raise ValueError('Do not overwrite earlier acceptance receipts.')
    sample = json.loads((OUTPUT / ('nontechnical_recheck.json' if recheck else 'nontechnical.json')).read_text(encoding='utf-8'))
    assert sample['status'] == 'passed'
    metadata = sample['metadata']
    root = Path(sample['root'])
    settings = get_settings().model_copy(update={'repo_allowed_roots': (root.parent.parent.parent,),
        'jwt_secret_key': SecretStr('scope-' + uuid4().hex),
        'mcp_api_key': SecretStr('scope-mcp-' + uuid4().hex), 'deepseek_api_key': None})
    password = os.environ.get('DEVAGENT_TEST_OWNER_PASSWORD') or subprocess.run(
        ['docker','exec','edu_agent_postgres','printenv','POSTGRES_PASSWORD'],
        check=True,capture_output=True,text=True,timeout=15).stdout.strip()
    engine = create_engine(settings.database_url.set(drivername='postgresql+psycopg',username='eduagent_user',password=password),
                           echo=False,hide_parameters=True)
    record = {'transport': 'real TCP/password/JWT/PostgreSQL/Catalog/Git', 'checks': [],
              'controlled_variants': 'Only threshold/null fixtures alter scores; original real low sample preserved.',
              'model_agent_calls': 0}
    listener = server = serving = None
    try:
        with engine.connect() as connection:
            before = snapshot(connection); connection.rollback(); outer = connection.begin()
            try:
                users = [uuid4(),uuid4()]; repos = [uuid4(),uuid4()]; session_id = uuid4()
                names = ['score_' + u.hex for u in users]
                fixture_password = 'scope-acceptance-password-20261204'
                for user, name in zip(users,names):
                    connection.execute(insert(User).values(id=user,username=name,password_hash=hash_password(fixture_password)))
                connection.execute(text('SET LOCAL ROLE devagent_user'))
                # Same actual commit and snapshot, distinct owners/identities; no historical repository rows changed.
                for user, repo in zip(users,repos):
                    connection.execute(insert(Repository).values(id=repo,owner_id=user,alias='scope-fixture',
                        root_path=str(root),source_url=sample['url'],source_metadata=metadata))
                lock = threading.RLock(); borrowed = BorrowedEngine(connection,lock)
                monkeypatch.setattr(dev_tools_server,'RepositoryCatalog',lambda cfg: RepositoryCatalog(cfg,engine=borrowed))
                app = create_app(settings); database = TransactionDatabase(connection,lock)
                app.state.database = database; store = ReportStore(database)
                app.state.report_service = ReportService(store); app.state.report_service.initialized = True
                listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(128)
                port=listener.getsockname()[1];record['temporary_port']=port
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',access_log=False))
                serving=asyncio.create_task(server.serve(sockets=[listener]))
                async def ready():
                    while not server.started:
                        if serving.done():await serving;raise RuntimeError('Temporary server failed.')
                        await asyncio.sleep(.02)
                await asyncio.wait_for(ready(),15)
                async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',timeout=30,trust_env=False) as client:
                    headers=[]
                    for name in names:
                        response=await client.post('/api/v1/auth/login',json={'username':name,'password':fixture_password})
                        assert response.status_code==200
                        headers.append({'Authorization':'Bearer '+response.json()['access_token']})
                    for i in range(2):
                        own=await client.get(f'/api/v1/repositories/{repos[i]}/intake',headers=headers[i])
                        assert own.status_code==200 and own.json()['source_metadata']['assessment']['score']==0
                        assert (await client.get(f'/api/v1/repositories/{repos[1-i]}/intake',headers=headers[i])).status_code==404
                        foreign=await client.post('/api/v1/unified/chat',headers=headers[i],json={
                            'session_id':str(session_id),'repo_id':str(repos[1-i]),'message':'审查仓库'})
                        assert foreign.status_code==404
                        rejected=await client.post('/api/v1/unified/chat',headers={**headers[i],'X-DevAgent-User':str(users[1-i])},json={
                            'session_id':str(session_id),'repo_id':str(repos[i]),'message':'审查仓库'})
                        assert rejected.status_code==403 and rejected.json()['error']['code']=='REPOSITORY_SCOPE_REJECTED'
                        assert '低于30分' in rejected.json()['error']['message']
                        # Catalog gate is reached before unsupported filename/path resolution.
                        source=await client.get(f'/api/v1/repositories/{repos[i]}/source',headers=headers[i],
                            params={'commit':metadata['fetched_commit'],'path':'README.md','end_line':1})
                        assert source.status_code==403
                    record['checks'].append('two-user real low report/source 403; foreign intake/report 404; forged header cannot bypass')
                    assert connection.scalar(select(Report.id).where(Report.user_id.in_(users))) is None
                    # A saved high score owned by B cannot admit A's low repository or expose B's data.
                    high=copy.deepcopy(metadata)
                    for dimension in high['assessment']['scoring']['dimensions'].values():dimension['score']=70
                    high['assessment']['scoring'].update(score=70,grade='high',professional_tasks_allowed=True)
                    high['assessment'].update(score=70,grade='high')
                    connection.execute(update(Repository).where(Repository.id==repos[1]).values(source_metadata=high))
                    assert (await client.get(f'/api/v1/repositories/{repos[1]}/intake',headers=headers[0])).status_code==404
                    with pytest.raises(RepositoryScopeRejected):
                        with RepositoryCatalog(settings,engine=borrowed).locked(repos[0],users[0]):pass
                    record['checks'].append('same commit/different owner; foreign high assessment cannot bypass owned low assessment')
                    for score in (30,69,70,None):
                        value=copy.deepcopy(metadata);facts=value['assessment'];audit=facts['scoring']
                        if score is None:
                            audit.update(evidence_status='partial',missing_evidence=['controlled missing source'],
                                dimensions={},score=None,grade=None,professional_tasks_allowed=None)
                            facts.update(status='awaiting_evidence',score=None,grade=None)
                        else:
                            for dimension in audit['dimensions'].values():dimension['score']=score
                            audit.update(score=score,grade=grade_score(score),professional_tasks_allowed=True)
                            facts.update(score=score,grade=grade_score(score))
                        connection.execute(update(Repository).where(Repository.id==repos[0]).values(source_metadata=value))
                        with RepositoryCatalog(settings,engine=borrowed).locked(repos[0],users[0]):pass
                        # Exercise create and prepare directly with real SQL, without dispatching unauthorized phase-three tasks.
                        from backend.core.orchestrator import OrchestratorRequest
                        report=uuid4()
                        await store.create(OrchestratorRequest(session_id=session_id,repo_id=repos[0],message='受控准入验证'),users[0],report)
                        await store.prepare_agent_input(report,users[0],session_id,'repo_qa',{'repo_id':str(repos[0])})
                    record['checks'].append('30/69/70 and partial-null pass Catalog/create/prepare without Agent execution')
                    connection.execute(update(Repository).where(Repository.id==repos[0]).values(source_metadata=metadata))
                    processing=uuid4()
                    connection.execute(insert(Report).values(id=processing,user_id=users[0],repo_id=None,session_id=session_id,
                        task_type='auto',status='processing',input={'task_type':'auto','payload':{}}))
                    with pytest.raises(RepositoryScopeRejected):
                        await store.prepare_agent_input(processing,users[0],session_id,'repo_qa',{'repo_id':str(repos[0])})
                    from fastapi import HTTPException
                    with pytest.raises(HTTPException) as denied:
                        await store.prepare_agent_input(processing,users[0],session_id,'repo_qa',{'repo_id':str(repos[1])})
                    assert denied.value.status_code==404
                    row=connection.execute(select(Report.repo_id,Report.input).where(Report.id==processing)).one()
                    assert row.repo_id is None and row.input=={'task_type':'auto','payload':{}}
                    record['checks'].append('history prepare low denied before mutation; foreign high denied; report association unchanged')
                record['status']='passed'
            finally:
                if server:server.should_exit=True
                if serving:await asyncio.wait_for(serving,20)
                if listener:listener.close()
                outer.rollback();after=snapshot(connection);connection.rollback()
                record.update(before_hashes=before,after_hashes=after,protected_data_unchanged=before==after)
                assert before==after
    except BaseException as exc:
        record.update(status='failed',error_type=type(exc).__name__);raise
    finally:
        engine.dispose();target.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
