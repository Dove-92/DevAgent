"""Offline tests for public-reference boundaries; real acceptance is separate."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.core import public_knowledge as public
from backend.core.public_knowledge import prepare_public_knowledge as real_prepare
from backend.agents.contracts import PublicKnowledgeReference


def reference(**updates):
    return PublicKnowledgeReference(chunk_id='a'*64,document_id='b'*64,version_id='c'*64,
        version='v1',source_url='https://docs.python.org/3.11/library/ast.html',title='AST',
        category='general_dev',file_path='parsed/ast.md',start_line=1,end_line=3,
        content_hash='d'*64,score=.9,**updates)


def knowledge():
    return dict(public.empty_context(),status='matched',references=[reference().model_dump(mode='json')],
                text='[公共知识P1] official AST reference')


def test_public_reference_cannot_become_repository_evidence():
    with pytest.raises(ValidationError):reference(namespace='other_tenant')
    assert 'repository' not in reference().model_dump()
    assert public.reference_messages(public.empty_context())==[]
    messages=public.reference_messages(knowledge())
    assert messages[0].type=='system' and '[来源N]' in messages[0].content
    assert '不是用户仓库源码' in messages[1].content


def test_task_api_hints_take_priority_over_unrelated_source_helpers():
    query,categories=public.task_query('test_gen','unittest assertRaises异常断言','unrelated tuple helper')
    assert 'unittest' in query and 'assertRaises' in query and 'tuple' not in query
    assert categories==['general_dev']
    _,categories=public.task_query('repo_qa','theUser的Python数据如何处理','epsilon value')
    assert categories==['general_dev']  # "heu"/"psi" inside ordinary words are not domain hints.
    query,_=public.task_query('repo_qa','请解释unittest assertRaises的规则，base64_decode是项目函数','')
    assert 'assertRaises' in query and 'base64_decode' not in query
    query,_=public.task_query('code_review','审查 handler.go','func handler() {}')
    assert 'Go' in query and 'Python' not in query
    _,categories=public.task_query('repo_qa','SPU HEU实验scale说明','')
    assert set(categories)=={'secretflow','privacy','interop','internship'}
    query,categories=public.task_query('bug_locator','RuntimeWarning followed by Traceback ValueError: bad','')
    assert '告警' in query and categories==['general_dev','internship']


@pytest.mark.asyncio
async def test_optional_lookup_failure_is_nonfatal_and_does_not_expose_payload(monkeypatch):
    def broken(*args):raise RuntimeError('private task text must not be echoed')
    monkeypatch.setattr(public,'search_task_knowledge',broken)
    result=await real_prepare('repo_qa','question')
    assert result['status']=='unavailable' and result['references']==[]
    assert 'private task' not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('role',['code_review','repo_qa','test_gen','bug_locator'])
@pytest.mark.parametrize('has_reference',[True,False])
async def test_all_agent_model_boundaries_receive_separate_reference(monkeypatch,role,has_reference):
    from backend.agents.code_review import nodes as review
    from backend.agents.repo_qa import nodes as qa
    from backend.agents.test_gen import nodes as tg
    from backend.agents.bug_locator import nodes as bug
    from backend.agents.contracts import ExecutionContext, HistoricalTaskContext, ReportReference
    from backend.core.diff_parser import parse_unified_diff
    calls=[];lookups=[]
    selected=knowledge() if has_reference else public.empty_context()
    async def lookup(*args):
        lookups.append(args)
        return selected
    monkeypatch.setattr(public,'prepare_public_knowledge',lookup)
    class Model:
        async def ainvoke(self,messages):
            calls.append(messages)
            if role=='code_review':return {'findings':[]}
            if role=='repo_qa':return {'answer':'源码行为[来源1]','sufficient':True,'citation_ids':[1]}
            if role=='test_gen':return {'scenarios':[{'category':c,'description':c,'expected':'observed'} for c in ('normal','boundary','exception')],'generated_code':'def test_case():\n    assert True\n'}
            return {'sufficient':False,'candidates':[],'limitations':['missing runtime data']}
    module,factory={'code_review':(review,'get_review_model'),'repo_qa':(qa,'get_answer_model'),
                    'test_gen':(tg,'get_test_model'),'bug_locator':(bug,'get_diagnosis_model')}[role]
    monkeypatch.setattr(module,factory,lambda:Model())
    upstream=HistoricalTaskContext(reference=ReportReference(report_id=uuid4(),task_type='code_review'),
        status='done',result={'findings':[{'condition':'upstream-finding-SPU'}]}) if role=='test_gen' else None
    context=ExecutionContext(user_id=uuid4(),session_id=uuid4(),request_id=uuid4(),upstream_review=upstream)
    runtime=SimpleNamespace(context=context)
    if role=='code_review':
        patch='diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x=1\n+x=2\n'
        state={'input':{'patch':patch},'parsed_diff':parse_unified_diff(patch).model_dump(mode='json'),
               'context_blocks':[{'text':'CURRENT_SOURCE'}],'warnings':[]}
        output=await review.run_three_dimensions_node(state,runtime)
        assert len(calls)==3
    elif role=='repo_qa':
        output=await qa.generate_answer_node({'input':{'question':'current question'},'context_text':'CURRENT_SOURCE',
            'selected_sources':[{}],'warnings':[]},runtime)
    elif role=='test_gen':
        output=await tg.generate_tests_node({'input':{'expected_behavior':'current behavior'},
            'target_source':{'source':'CURRENT_SOURCE','module':'sample'},'warnings':[]},runtime)
        assert 'upstream-finding-SPU' in lookups[0][2]
        assert any('上游Code Review实际结果' in m.content for m in calls[0])
        assert context.upstream_review.result=={'findings':[{'condition':'upstream-finding-SPU'}]}
    else:
        output=await bug.analyze_causes_node({'input':{'repo_id':str(uuid4()),
            'traceback':'RuntimeWarning: unverified log signal\n'*8+'ValueError: bad'},
            'parsed_exception':{'type':'ValueError','message':'bad'},'parsed_trace':{'exceptions':[]},
            'frames':[],'context_text':'CURRENT_SOURCE','limitations':[],'selected_sources':[],
            'resolved_commit':'a'*40,'warnings':[]},runtime)
        assert output['evidence_status']=='insufficient'  # Public reference cannot establish a location.
        warning_context=next(m.content for m in calls[0] if m.content.startswith('当前日志中的脱敏告警'))
        assert warning_context.count('RuntimeWarning')==6
        assert '不能作为代码位置证据' in warning_context
    assert output['public_knowledge']['references']==selected['references']
    for messages in calls:
        assert any(knowledge()['text'] in m.content for m in messages)==has_reference
        assert any('CURRENT_SOURCE' in m.content for m in messages)
