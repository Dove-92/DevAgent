"""Offline scope branches + real temporary Git blobs; not normal-service acceptance."""
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import subprocess

import pytest

from backend.agents.contracts import ExecutionContext
from backend.agents.repo_qa.state import RepoQAInput
from backend.core import dynamic_source as dynamic
from backend.core.repo_access import GitRepository,failure
from backend.core.repository_assessment import TreeEntry,assess_repository,GithubSourceMetadata


@pytest.fixture
def snapshot(tmp_path,monkeypatch):
    root=tmp_path/'snapshot';root.mkdir()
    files={'pyproject.toml':'[project]\nname="fixture"\nversion="1.0"\n',
           'maths.py':'def increment(value):\n    return value + 1\n\ndef broken(value):\n    return value["key"]\n',
           'README.md':'# Fixture\nPython arithmetic functions.\n'}
    for name,content in files.items():(root/name).write_text(content,encoding='utf-8',newline='\n')
    def git(*args):return subprocess.run(['git','-C',str(root),*args],capture_output=True,text=True,check=True).stdout
    git('init','--quiet','--template=');git('config','--local','core.autocrlf','false');git('add','--','.')
    git('-c','user.name=DevAgent test','-c','user.email=devagent-test@example.invalid','commit','--quiet','-m','isolated source fixture')
    commit=git('rev-parse','HEAD').strip();identity,owner,session=uuid4(),uuid4(),uuid4()
    settings=SimpleNamespace(repo_allowed_roots=(tmp_path,))
    repository=GitRepository(root,(tmp_path,))
    entries=[]
    for item in repository.git('ls-tree','-rz','--full-tree',commit).split(b'\0'):
        if item:
            info,name=item.split(b'\t',1);mode,kind,oid=info.decode().split()
            entries.append(TreeEntry(path=name.decode(),mode=mode,object_id=oid,size=len(repository.read_blob(oid).encode())))
    facts=assess_repository(commit,entries,repository.read_blob)
    assert facts.scoring.evidence_status=='sufficient' and facts.score>=70
    metadata=GithubSourceMetadata(repository_owner='fixture',repository_name='source',default_branch='main',
        fetched_commit=commit,fetched_at=datetime.now(timezone.utc),tree=entries,assessment=facts).model_dump(mode='json')
    record=SimpleNamespace(id=identity,owner_id=owner,root_path=str(root),index_status='not_indexed',
        indexed_commit=None,source_metadata=metadata)
    class Catalog:
        def __init__(self):self.settings=settings
        @contextmanager
        def read_locked(self,repo,user):
            if repo!=identity or user!=owner:raise failure('REPOSITORY_NOT_FOUND','Not owned.')
            yield SimpleNamespace(record=record)
        def close(self):pass
    monkeypatch.setattr(dynamic,'RepositoryCatalog',lambda cfg:Catalog())
    context=ExecutionContext(user_id=owner,session_id=session,request_id=uuid4())
    return SimpleNamespace(root=root,commit=commit,record=record,context=context,catalog=Catalog(),
        request=RepoQAInput(repo_id=identity,session_id=session,question='解释`maths.py`中的`increment`函数'))


def test_direct_ast_source_works_without_vector_clients(snapshot,monkeypatch):
    s=snapshot
    # This branch must not need an embedder, reranker or Milvus client.
    from backend.core import knowledge_base
    monkeypatch.setattr(knowledge_base,'KnowledgeBaseClient',lambda:pytest.fail('No repository vector client needed.'))
    result=dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,['maths.py'],['increment'])
    assert result['evidence_status']=='sufficient' and 'return value + 1' in result['context_text']
    assert result['retrieval_metadata']['top_score'] is None and result['retrieval_metadata']['reranked']==0
    assert result['selected_sources'][0]['commit']==s.commit and result['selected_sources'][0]['symbol']=='increment'


def test_no_source_or_ambiguous_symbol_remains_insufficient(snapshot):
    s=snapshot
    result=dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,[],['missing'])
    assert result['evidence_status']=='insufficient' and result['selected_sources']==[]
    assert result['retrieval_metadata']['top_score'] is None


def test_readme_overview_is_explicitly_bounded(snapshot):
    s=snapshot
    result=dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,[],[])
    assert result['selected_sources'][0]['file_path']=='README.md'
    assert any('OVERVIEW' in w for w in result['warnings'])


def test_pending_is_not_low_and_does_not_admit_professional_execution(snapshot):
    s=snapshot
    audit=s.record.source_metadata['assessment']
    audit.update(status='awaiting_evidence',score=None,grade=None)
    audit['scoring'].update(evidence_status='partial',missing_evidence=['manifest'],dimensions={},score=None,
                           grade=None,professional_tasks_allowed=None)
    with pytest.raises(Exception) as error:dynamic.agent_snapshot(s.request,s.context,'repo_qa')
    assert error.value.code=='REPOSITORY_ASSESSMENT_REQUIRED'
    assert '未按低分拒绝' in str(error.value)


@pytest.mark.parametrize('agent',['code_review','repo_qa','test_gen','bug_locator'])
def test_all_agents_refuse_foreign_owner_before_model(snapshot,agent):
    s=snapshot
    with pytest.raises(Exception) as error:
        dynamic.agent_snapshot(s.request,s.context.model_copy(update={'user_id':uuid4()}),agent)
    assert error.value.code=='REPOSITORY_NOT_FOUND'


def test_fixed_commit_mismatch_and_unsupported_language_cannot_execute(snapshot):
    s=snapshot
    bad=SimpleNamespace(repo_id=s.request.repo_id,commit='a'*40,path='maths.py')
    with pytest.raises(Exception) as error:dynamic.agent_snapshot(bad,s.context,'test_gen')
    assert error.value.code=='GITHUB_COMMIT_MISMATCH'
    bad.commit=s.commit;bad.path='native.cpp'
    with pytest.raises(Exception) as error:dynamic.agent_snapshot(bad,s.context,'test_gen')
    assert error.value.code=='TARGET_UNSUPPORTED'


def test_direct_bug_frame_is_packaged_without_index(snapshot,monkeypatch):
    s=snapshot
    from backend.agents.bug_locator import nodes
    from backend.agents.bug_locator.state import BugLocatorInput
    from backend.core.traceback_parser import parse_traceback
    monkeypatch.setattr(nodes,'get_catalog',lambda:s.catalog)
    trace='Traceback (most recent call last):\n  File "maths.py", line 5, in broken\n    return value["key"]\nKeyError: key'
    request=BugLocatorInput(repo_id=s.request.repo_id,commit=s.commit,traceback=trace)
    result=nodes.prepare_context(request,s.context,parse_traceback(trace))
    assert result['evidence_status']=='sufficient' and not result['index_checked']
    assert result['selected_sources'][0]['symbol']=='broken'
    assert result['frames'][0]['source'] is not None
    assert result['retrieval']['top_score'] is None


def test_legacy_local_repository_keeps_index_rule(snapshot):
    s=snapshot;s.record.source_metadata={}
    assert dynamic.agent_snapshot(s.request,s.context,'repo_qa') is None
    with pytest.raises(Exception) as error:
        dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,[],[])
    assert error.value.code=='INDEX_NOT_READY'


@pytest.mark.parametrize('path,expected',[('/workspace/maths.py','sufficient'),
    ('/workspace/../../maths.py','insufficient'),('/other/maths.py','insufficient')])
def test_only_fixed_container_mount_is_mapped_to_verified_sources(snapshot,monkeypatch,path,expected):
    s=snapshot
    from backend.agents.bug_locator import nodes
    from backend.agents.bug_locator.state import BugLocatorInput
    from backend.core.traceback_parser import parse_traceback
    monkeypatch.setattr(nodes,'get_catalog',lambda:s.catalog)
    trace=f'Traceback (most recent call last):\n  File "{path}", line 5, in broken\n    return value["key"]\nKeyError: key'
    request=BugLocatorInput(repo_id=s.request.repo_id,commit=s.commit,traceback=trace)
    result=nodes.prepare_context(request,s.context,parse_traceback(trace))
    assert result['evidence_status']==expected


def test_foreign_tool_hint_and_path_are_not_promoted_to_evidence(snapshot):
    s=snapshot
    hint=SimpleNamespace(repository=uuid4(),commit=s.commit,file_path='maths.py')
    with pytest.raises(Exception) as error:
        dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,[],[],[hint])
    assert error.value.code=='INVALID_SOURCE'
    with pytest.raises(Exception) as error:
        dynamic.direct_qa_context(s.request,s.context,SimpleNamespace(record=s.record),s.catalog,['.env'],[])
    assert error.value.code=='PATH_DENIED'


def test_scope_notice_is_separate_from_source_and_public_knowledge(snapshot):
    s=snapshot;scope=dynamic.agent_snapshot(s.request,s.context,'repo_qa')
    messages=dynamic.scope_messages({'repository_scope':scope})
    assert len(messages)==1 and '不是源码证据' in messages[0].content
    assert not dynamic.scope_warnings(scope)
    scope['grade']='medium'
    assert 'SCOPE_MEDIUM' in dynamic.scope_warnings(scope)[0]


def test_bug_prompt_uses_explicit_source_ids_not_frame_indices():
    import json
    from backend.agents.bug_locator.prompts import diagnosis_prompt,SYSTEM_PROMPT
    result=json.loads(diagnosis_prompt({},[],[{'frame_index':4,'verified_source_id':1}],'[来源1] verified',[],[1]))
    assert result['allowed_source_ids']==[1] and result['frames'][0]['frame_index']==4
    assert '不能使用frame_index' in SYSTEM_PROMPT
