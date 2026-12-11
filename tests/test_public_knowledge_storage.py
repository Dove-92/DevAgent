"""Offline guards for administrator source storage; no live writes or model substitutes."""
from copy import deepcopy
from pathlib import Path
import runpy

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'docs/public_knowledge_batch1_20261203'


@pytest.fixture
def admin():
    return runpy.run_path(str(SCRIPTS / 'public_knowledge_admin.py'))


@pytest.fixture
def prepare():
    return runpy.run_path(str(SCRIPTS / 'prepare_corpus.py'))


def test_version_identity_keeps_content_and_commit_versions_distinct(admin):
    source = dict(version='v1', commit='a'*40, content_sha256='b'*64)
    original = admin['version_identity'](source)
    assert original == admin['version_identity'](deepcopy(source))
    assert original != admin['version_identity']({**source, 'content_sha256':'c'*64})
    assert original != admin['version_identity']({**source, 'version':'v2'})
    assert original != admin['version_identity']({**source, 'commit':'d'*40})


def source_record():
    return dict(namespace='devagent_public_v1', document_id='d'*64, version_id='e'*64,
        source_url='https://github.com/secretflow/spu/blob/'+'a'*40+'/README.md',
        source_kind='official_github', commit_sha='a'*40, version='v1',
        collection_name='knowledge_domain', collection_status='indexed', category='secretflow',
        metadata=dict(repository_url='https://github.com/secretflow/spu', path='README.md',
                      chunks=[dict(id='c'*64, content_hash='f'*64)]))


def test_provenance_is_scoped_and_never_guesses_latest(admin):
    r=source_record()
    mapped=admin['registered_metadata']([r])
    assert mapped['c'*64]['version_id']==r['version_id']
    with pytest.raises(ValueError,match='Foreign'):
        admin['registered_metadata']([{**r,'namespace':'other_project'}])
    with pytest.raises(ValueError,match='Ambiguous'):
        admin['registered_metadata']([r,{**r,'version_id':'f'*64}])


def test_category_restriction_does_not_read_local_staging(admin):
    assert 'devagent_public_v1' in admin['scope']('privacy')
    with pytest.raises(ValueError):admin['scope']('foreign_namespace')


def test_explicit_multi_category_keeps_namespace_and_single_category_semantics(admin):
    single=admin['scope']('privacy')
    assert single==admin['scope'](['privacy'])==admin['scope'](['privacy','privacy'])
    combined=admin['scope'](['privacy','interop'])
    assert combined.startswith('tenant_id == "devagent_public_v1" and course_id in ')
    import json
    groups=json.loads(combined.split('course_id in ')[1])
    assert len(groups)==2
    assert all(admin['scope'](c).split('course_id == ')[1].strip('"') in groups for c in ('privacy','interop'))
    assert admin['scope']('secretflow').split('course_id == ')[1].strip('"') not in groups


@pytest.mark.parametrize('categories',[[],['privacy','other_tenant'],['privacy',None],{'privacy':True},True])
def test_bad_multi_category_never_relaxes_filter(admin,categories):
    with pytest.raises(ValueError):admin['scope'](categories)


@pytest.mark.parametrize('path,commit', [('README.md','main'), ('../private','a'*40),
    ('/etc/passwd','a'*40),('x?raw=1','a'*40),('x\\y','a'*40)])
def test_github_fetch_requires_pinned_file(prepare,path,commit):
    r=source_record();r['metadata']['path']=path;r['commit_sha']=commit
    with pytest.raises(ValueError):prepare['fetch_url'](r)


def test_redirect_cannot_reach_local_services(prepare):
    def respond(request):
        return httpx.Response(302,headers={'location':'http://127.0.0.1:5433/'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError,match='Unapproved'):
            prepare['checked_download'](client,'https://docs.python.org/test')


def test_temporary_files_removed_on_parse_failure(prepare,tmp_path,monkeypatch):
    monkeypatch.setitem(prepare['get_content'].__globals__,'DATA',tmp_path)
    source=dict(source_kind='official_website',source_url='https://docs.python.org/test',
                title='Not an article',metadata={})
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=b'<nav>menu only</nav>'))) as client:
        with pytest.raises(ValueError,match='bounded main'):
            prepare['get_content'](source,client)
    assert list((tmp_path/'temporary').iterdir())==[]


def test_pinned_fetch_preserves_first_batch_terminal_newline(prepare,tmp_path,monkeypatch):
    monkeypatch.setitem(prepare['get_content'].__globals__,'DATA',tmp_path)
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=b'official\r\ntext\n'))) as client:
        content,url=prepare['get_content'](source_record(),client)
    assert content=='official\ntext\n\n'
    assert '/'+('a'*40)+'/README.md' in url
    assert list((tmp_path/'temporary').iterdir())==[]


def test_recovery_rejects_content_or_position_corruption(prepare):
    content='# Target\n\nKnown source\n'
    start,end,heading,text=next(prepare['windows'](content))
    r=source_record();r['content_sha256']=prepare['digest'](content)
    chunk_id=prepare['digest']('devagent_public_v1\n'+r['document_id']+'\n'+str(start)+'\n'+prepare['digest'](text))
    r['metadata']['chunks']=[dict(id=chunk_id,start_line=start,end_line=end,heading=heading,
                                 content_hash=prepare['digest'](text))]
    assert prepare['check_recovered_chunks'](r,content)==1
    with pytest.raises(ValueError,match='differs'):prepare['check_recovered_chunks'](r,content+'extra')
    r['metadata']['chunks'][0]['start_line']+=1
    with pytest.raises(ValueError,match='position'):prepare['check_recovered_chunks'](r,content)
