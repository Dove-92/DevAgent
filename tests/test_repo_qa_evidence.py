"""Focused evidence diagnostics and gating; not a rerun of frozen evaluations."""
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core.code_loader import make_chunk
from backend.core.knowledge_base import KnowledgeBaseClient
from backend.agents.repo_qa.evidence import plain_symbols, definition_matches, direct_definitions, local_helpers, evidence_decision, asks_for_definition
from backend.core.reranker import RankedDocument
from backend.core.source_context import assemble_context


def chunk(symbol='parse_payload',content='def parse_payload(value):\n    return to_bytes(value)',path='source.py',repo=None):
    return make_chunk(repo or uuid4(),'a'*40,path,symbol,1,len(content.splitlines()),content)


def test_plain_symbols_accept_unquoted_names_without_treating_paths_as_functions():
    assert plain_symbols('Explain parse_payload and Store.load. See src/source.py.')==['parse_payload','Store.load']
    assert plain_symbols('How does Kubernetes HPA autoscale GPU inference pods?')==[]


def test_definition_policy_does_not_reclassify_plain_configuration_questions():
    assert asks_for_definition('base64_decode 函数如何实现？')
    assert asks_for_definition('Explain the implementation of parse_payload')
    assert not asks_for_definition('What is the value of CACHE_LIMIT?')


def test_unpinned_context_keeps_original_behavior_for_other_agents():
    c=chunk();ranked=[RankedDocument(c,.9,False)]*3
    _,sources,_=assemble_context(ranked)
    assert sources==[c.source]*3


@pytest.mark.parametrize('content',["value = 'parse_payload'",'def parse_payload(value):\n    pass','def parse_payload(value):\n    """Not implemented."""','def parse_payload('])
def test_mentions_stubs_and_invalid_slices_are_not_definition_evidence(content):
    c=chunk(content=content)
    assert not definition_matches(c,'parse_payload')
    assert not evidence_decision([RankedDocument(c,.99,False)],.99,.75,['parse_payload'],[])[0]


def test_verified_definition_is_evidence_without_fabricating_a_higher_score():
    c=chunk();ranked=[RankedDocument(c,.66,False)]
    definitions=direct_definitions([c],['parse_payload'])
    enough,reason=evidence_decision(ranked,.66,.75,['parse_payload'],definitions)
    assert enough and reason=='verified_definition' and ranked[0].score==.66
    assert local_helpers(c)==['to_bytes']


def test_missing_ambiguous_or_not_reranked_definition_is_refused():
    one=chunk();two=chunk(path='other.py')
    assert direct_definitions([one,two],['parse_payload'])==[]
    assert direct_definitions([one,two],['parse_payload'],['source.py'])==[one]
    assert not evidence_decision([], .99,.75,['parse_payload'],[one])[0]
    assert not evidence_decision([RankedDocument(one,.99,False)],.99,.75,['parse_payload','not_present'],[])[0]


def test_unrelated_semantic_question_stays_below_original_guard():
    c=chunk();ranked=[RankedDocument(c,.0015,False)]
    assert evidence_decision(ranked,.0015,.75,[],[])==(False,'semantic_threshold')
    assert evidence_decision(ranked,.9,.75,[],[])[0]


def test_context_pins_definition_and_helper_without_changing_default_other_agents():
    main=chunk();helper=chunk('to_bytes','def to_bytes(value):\n    return value',repo=main.source.repository)
    module=chunk('<module>','import base64',repo=main.source.repository)
    ranked=[RankedDocument(module,.67,False),RankedDocument(main,.66,False),RankedDocument(helper,.1,False)]
    _,original,_=assemble_context(ranked)
    text,pinned,_=assemble_context(ranked,pinned=[main,helper])
    assert original==[module.source,main.source,helper.source]
    assert pinned==[main.source,helper.source,module.source]
    assert text.count('[来源1]')==1 and len(pinned)==3


@pytest.mark.asyncio
async def test_model_can_still_refuse_after_structural_evidence_passes(monkeypatch,legacy_snapshot_catalog):
    from backend.agents.repo_qa import nodes
    from backend.agents.repo_qa.graph import run_repo_qa
    from backend.agents.repo_qa.state import RepoQAInput
    from backend.agents.contracts import ExecutionContext
    c=chunk();session=uuid4();calls=[]
    prepared={'resolved_commit':'a'*40,'ranked_chunks':[],'context_text':c.content,
        'selected_sources':[c.source.model_dump(mode='json')],'evidence_status':'sufficient','warnings':[],
        'retrieval_metadata':{'commit':'a'*40,'candidates':1,'reranked':1,'top_score':.66,'elapsed_ms':1}}
    monkeypatch.setattr(nodes,'prepare_retrieval',lambda *a:prepared)
    monkeypatch.setattr(nodes,'validate_snapshot',lambda *a:None)
    monkeypatch.setattr(nodes,'get_settings',lambda:SimpleNamespace(llm_timeout_seconds=1))
    class Model:
        async def ainvoke(self,messages):
            calls.append(1)
            return {'answer':'The source does not implement the requested external system.','sufficient':False,'citation_ids':[]}
    monkeypatch.setattr(nodes,'get_answer_model',lambda:Model())
    response=await run_repo_qa(RepoQAInput(repo_id=c.source.repository,session_id=session,question='Explain parse_payload'),
        context=ExecutionContext(user_id=uuid4(),session_id=session,request_id=uuid4()))
    assert response.status=='partial' and not response.data.sources and calls==[1]


def test_hybrid_diagnostics_preserve_raw_score_and_original_chunks(monkeypatch,caplog):
    from backend.core import knowledge_base as kb
    import sys
    chunk=make_chunk(uuid4(),'a'*40,'source.py','parse_value',1,1,'def parse_value(): return 1')
    row={'id':chunk.id,'distance':.62,'entity':{**chunk.row(),'embedding':[1.0]+[0.0]*1023,'sparse_embedding':{7:.5}}}
    class Client:
        def hybrid_search(self,**kwargs):
            assert 'embedding' in kwargs['output_fields']
            return [[row]]
    monkeypatch.setitem(sys.modules,'pymilvus',SimpleNamespace(AnnSearchRequest=lambda **k:k,WeightedRanker=lambda *a:a))
    store=object.__new__(KnowledgeBaseClient)
    store.initialize_torch=False;store.score_diagnostics=True;store.client=Client();store.collection='devagent_code'
    with caplog.at_level(logging.INFO):
        results=store.hybrid_search(chunk.source.repository,'a'*40,[1.0]+[0.0]*1023,{7:.4})
    assert results==[chunk]
    assert 'dense_cosine' in caplog.text and 'hybrid_score' in caplog.text and 'sparse_ip' in caplog.text
    assert 'def parse_value' not in caplog.text
