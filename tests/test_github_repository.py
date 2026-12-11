"""Offline URL/security/fact contracts; live GitHub/PG/TCP acceptance is separate."""
from datetime import datetime,timezone
from types import SimpleNamespace
from uuid import uuid4
import sys

import pytest
from pydantic import ValidationError

from backend.core import github_repository as github
from backend.core.repository_assessment import TreeEntry,assess_repository,GithubSourceMetadata
from backend.core.repo_errors import RepositoryError


@pytest.mark.parametrize('url',[
    'http://github.com/a/b','https://example.com/a/b','https://github.com.evil/a/b',
    'https://user:pass@github.com/a/b','https://github.com:443/a/b','https://127.0.0.1/a/b',
    'git@github.com:a/b','file:///a/b','https://github.com/a/b/tree/main',
    'https://github.com/a/../b','https://github.com/a/%2e%2e',
    'https://github.com/a/b?token=secret','https://github.com/a/b#x',
    'https://github.com/a/b\\c',' https://github.com/a/b','https://github.com/a/b\n',
    'https://github.com./a/b','https://github.com/a//b','https://github.com/a/b//',
    'https://github.com/a/b?','https://github.com/a/b#'])
def test_only_canonical_public_repository_addresses(url):
    with pytest.raises(ValueError):github.normalize_github_url(url)


def test_request_never_accepts_owner_path_commit_or_metadata():
    assert github.normalize_github_url('https://GitHub.com/Pallets/ItsDangerous.git/')=='https://github.com/pallets/itsdangerous'
    for field,value in [('user_id',str(uuid4())),('root_path','/tmp/other'),('commit','a'*40),('source_metadata',{})]:
        with pytest.raises(ValidationError):github.GithubIntakeRequest(source_url='https://github.com/a/b',**{field:value})


@pytest.mark.parametrize('address',['127.0.0.1','10.1.1.1','169.254.169.254','224.0.0.1'])
def test_dns_private_or_special_addresses_fail_before_fetch(monkeypatch,address):
    monkeypatch.setattr(github.socket,'getaddrinfo',lambda *args:[(None,None,None,None,(address,443))])
    with pytest.raises(RepositoryError) as error:github.github_address()
    assert error.value.code=='GITHUB_TARGET_DENIED'


def test_invalid_owner_or_url_never_creates_cache(tmp_path,monkeypatch):
    monkeypatch.setattr(github,'github_address',lambda:(_ for _ in ()).throw(AssertionError('must not resolve')))
    settings=SimpleNamespace(repo_allowed_roots=(tmp_path,))
    with pytest.raises(ValueError):github.acquire_snapshot(settings,'../../bad','https://github.com/a/b')
    with pytest.raises(ValueError):github.acquire_snapshot(settings,uuid4(),'https://localhost/a/b')
    assert not list(tmp_path.iterdir())


def test_technical_facts_do_not_reject_industry_or_fabricate_score():
    sources={'a'*40:'from fastapi import FastAPI\n# banking payment service\n',
        'b'*40:'import secretflow as sf\n# PSI protocol adapter\n',
        'c'*40:'This project mentions HEU only, no implementation claim.\n'}
    entries=[TreeEntry(path=path,mode='100644',object_id=oid,size=len(sources[oid])) for path,oid in
        [('finance/payments.py','a'*40),('privacy/adapter.py','b'*40),('README.md','c'*40)]]
    facts=assess_repository('d'*40,entries,sources.__getitem__)
    assert facts.score is None and facts.grade is None and facts.status=='awaiting_evidence'
    assert facts.scoring.evidence_status=='partial' and facts.scoring.missing_evidence
    assert {'general_dev','secretflow'}<=set(facts.technical_directions)
    assert not any(e.technology=='PSI' for e in facts.evidence)  # A comment is not implementation evidence.
    assert {'finance','privacy'}<={m.path for m in facts.modules}
    assert any(e.technology=='FastAPI' and e.basis=='source_import' for e in facts.evidence)
    assert any(e.technology=='HEU' and e.basis=='documentation_mention' for e in facts.evidence)
    with pytest.raises(ValidationError):type(facts).model_validate({**facts.model_dump(),'score':29})
    metadata=GithubSourceMetadata(repository_owner='a',repository_name='b',default_branch='main',
        fetched_commit='d'*40,fetched_at=datetime.now(timezone.utc),tree=entries,assessment=facts)
    with pytest.raises(ValidationError):GithubSourceMetadata.model_validate({**metadata.model_dump(),'fetched_commit':'e'*40})


def test_git_transport_has_no_credentials_redirects_or_shell(tmp_path,monkeypatch):
    monkeypatch.setenv('GIT_CONFIG_COUNT','1');monkeypatch.setenv('HTTPS_PROXY','http://127.0.0.1:9999')
    runner=github.SnapshotGit(tmp_path,'140.82.112.3')
    assert 'http.followRedirects=false' in runner.command and 'http.sslVerify=true' in runner.command
    assert 'credential.helper=' in runner.command and 'core.symlinks=false' in runner.command
    assert 'GIT_CONFIG_COUNT' not in runner.environment and 'HTTPS_PROXY' not in runner.environment
    assert not any('token' in item.lower() for item in runner.command)


def test_only_existing_credential_free_system_proxy_is_used(monkeypatch,tmp_path):
    monkeypatch.setattr(github,'getproxies',lambda:{'https':'http://127.0.0.1:7897'})
    proxy=github.system_https_proxy()
    runner=github.SnapshotGit(tmp_path,'140.82.112.3',proxy=proxy)
    assert 'http.proxy=http://127.0.0.1:7897' in runner.command and 'http.sslVerify=true' in runner.command
    for value in ('http://user:secret@localhost:7897','file:///tmp/proxy','http://localhost:7897/path'):
        monkeypatch.setattr(github,'getproxies',lambda:{'https':value})
        with pytest.raises(RepositoryError):github.system_https_proxy()


def test_timeout_kills_only_own_command(tmp_path):
    runner=github.SnapshotGit(tmp_path,'140.82.112.3')
    runner.command=[sys.executable,'-B','-c','import time; time.sleep(10)']
    runner.deadline=github.time.monotonic()+.1
    with pytest.raises(RepositoryError) as error:runner.run()
    assert error.value.code=='GITHUB_TIMEOUT'


def test_cleanup_refuses_existing_unowned_directory(tmp_path):
    other=tmp_path/'keep';other.mkdir();(other/'source.py').write_text('preserve')
    with pytest.raises(RepositoryError):github.remove_owned_snapshot(other,tmp_path)
    assert (other/'source.py').read_text()=='preserve'
    owned=tmp_path/uuid4().hex;owned.mkdir();(owned/'new.py').write_text('owned')
    github.remove_owned_snapshot(owned,tmp_path)
    assert not owned.exists()


def test_fast_command_cannot_escape_final_disk_budget(tmp_path,monkeypatch):
    monkeypatch.setattr(github,'MAX_CACHE_BYTES',1024)
    runner=github.SnapshotGit(tmp_path,'140.82.112.3')
    runner.command=[sys.executable,'-B','-c',"open('oversize','wb').write(b'x'*2048)"]
    with pytest.raises(RepositoryError) as error:runner.run()
    assert error.value.code=='GITHUB_LIMIT'


def test_unreadable_or_lfs_sample_is_unknown_not_industry_refusal():
    entry=TreeEntry(path='finance/source.py',mode='100644',object_id='a'*40,size=30)
    def unreadable(_):raise github.failure('SOURCE_ENCODING','Unsupported encoding.')
    facts=assess_repository('b'*40,[entry],unreadable)
    assert facts.score is None and not facts.sampled_paths
    assert any('SOURCE_ENCODING_UNSUPPORTED' in note for note in facts.sampling_notes)
    facts=assess_repository('b'*40,[entry],lambda _:'version https://git-lfs.github.com/spec/v1\n')
    assert any('LFS_POINTER_ONLY' in note for note in facts.sampling_notes) and not facts.evidence


def test_document_theme_and_readme_mentions_are_not_project_dependencies():
    sources={'a'*40:'html_theme = "flask"\n','b'*40:'Mentions SecretFlow as a related reference.\n'}
    entries=[TreeEntry(path=path,mode='100644',object_id=oid,size=len(sources[oid])) for path,oid in
        [('docs/conf.py','a'*40),('README.md','b'*40)]]
    facts=assess_repository('c'*40,entries,sources.__getitem__)
    assert 'Flask' not in facts.stacks and 'SecretFlow' not in facts.stacks
    assert 'secretflow' not in facts.technical_directions
    assert any('Unconfirmed' in note for note in facts.related_content)


@pytest.mark.parametrize('outcome',['absent','registered','unconfirmed'])
def test_registration_error_only_cleans_confirmed_unregistered_cache(tmp_path,monkeypatch,outcome):
    from contextlib import contextmanager
    root=tmp_path/uuid4().hex;root.mkdir();(root/'source.py').write_text('owned')
    owner=uuid4();count=0
    class Engine:
        @contextmanager
        def connect(self):yield self
        def scalar(self,query):
            nonlocal count
            count+=1
            if count==1:return owner
            if outcome=='unconfirmed':raise RuntimeError('DB unavailable')
            return uuid4() if outcome=='registered' else None
    class Catalog:
        engine=Engine()
        def register(self,*args,**kwargs):raise RuntimeError('Registration acknowledgement unavailable')
        def close(self):pass
    metadata=SimpleNamespace(repository_name='repo',fetched_commit='a'*40,model_dump=lambda **kwargs:{})
    monkeypatch.setattr(github,'RepositoryCatalog',lambda _:Catalog())
    monkeypatch.setattr(github,'acquire_snapshot',lambda *args:(root,metadata))
    with pytest.raises(RuntimeError,match='Registration acknowledgement'):
        github.intake_repository(None,owner,github.GithubIntakeRequest(source_url='https://github.com/a/b'))
    assert root.exists()==(outcome!='absent')


def test_local_registration_derives_facts_without_audit_json(tmp_path,monkeypatch):
    commit='d'*40;oid='a'*40;content='def total(x):\n    return x + 1\n'
    operations=[]
    class Snapshot:
        root=tmp_path
        def __init__(self,*args):pass
        def clean_head(self):return commit
        def read_blob(self,key):assert key==oid;return content
        def ensure_unchanged(self,key):assert key==commit
    class Git:
        def __init__(self,*args,**kwargs):pass
        def run(self,*args,**kwargs):
            operations.append(args)
            if args[0]=='ls-remote':return b'ref: refs/heads/main\tHEAD\n'+(commit+'\tHEAD\n').encode()
            if args[0]=='ls-tree':return ('100644 blob '+oid+'\tsource.py\0').encode()
            if args[0]=='cat-file':return (oid+' blob '+str(len(content))+'\n').encode()
            raise AssertionError('Only read operations are expected')
    monkeypatch.setattr(github,'GitRepository',Snapshot)
    monkeypatch.setattr(github,'SnapshotGit',Git)
    monkeypatch.setattr(github,'github_address',lambda:'140.82.112.3')
    monkeypatch.setattr(github,'system_https_proxy',lambda:None)
    result=github.inspect_local_snapshot(SimpleNamespace(repo_allowed_roots=(tmp_path,)),tmp_path,'https://github.com/a/b',commit)
    assert result.default_branch=='main' and result.fetched_commit==commit
    assert result.tree[0].object_id==oid and result.assessment.observations[0].path=='source.py'
    assert result.assessment.score is None  # No invented dependency/build evidence.
    assert [op[0] for op in operations]==['ls-remote','ls-tree','cat-file']


def test_local_registration_rejects_commit_mismatch_before_network(tmp_path,monkeypatch):
    monkeypatch.setattr(github,'GitRepository',lambda *args:SimpleNamespace(clean_head=lambda:'a'*40))
    monkeypatch.setattr(github,'github_address',lambda:(_ for _ in ()).throw(AssertionError('must not resolve')))
    with pytest.raises(RepositoryError) as error:
        github.inspect_local_snapshot(SimpleNamespace(repo_allowed_roots=(tmp_path,)),tmp_path,'https://github.com/a/b','b'*40)
    assert error.value.code=='GITHUB_COMMIT_MISMATCH'


def test_fixed_commit_registration_cannot_override_backend_audit(tmp_path,monkeypatch):
    from backend.core import repo_access
    monkeypatch.setattr(repo_access,'GitRepository',lambda *args:SimpleNamespace(clean_head=lambda:'a'*40))
    catalog=repo_access.RepositoryCatalog.__new__(repo_access.RepositoryCatalog)
    catalog.settings=SimpleNamespace(repo_allowed_roots=(tmp_path,))
    with pytest.raises(RepositoryError) as error:
        catalog.register(tmp_path,'example',uuid4(),source_url='https://github.com/a/b',commit='a'*40,source_metadata={})
    assert error.value.code=='INVALID_INPUT'


@pytest.mark.parametrize('parameters',[
    ['--source-url','https://github.com/a/b'],['--commit','a'*40],['--source-metadata','{}']])
def test_register_cli_requires_paired_source_and_fixed_commit(monkeypatch,tmp_path,parameters):
    from scripts import repo_qa
    monkeypatch.setattr(sys,'argv',['repo_qa','--user-id',str(uuid4()),'register','--path',str(tmp_path),'--alias','example',*parameters])
    monkeypatch.setattr(repo_qa,'get_settings',lambda:(_ for _ in ()).throw(AssertionError('No settings/database on invalid arguments')))
    with pytest.raises(SystemExit) as error:repo_qa.main()
    assert error.value.code==2
