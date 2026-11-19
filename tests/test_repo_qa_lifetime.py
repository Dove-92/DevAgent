"""EduAgent-style cached model reuse, serialized retrieval and shutdown cleanup."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import io
import logging
import sys
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from backend.agents.contracts import ExecutionContext
from backend.agents.repo_qa import nodes
from backend.agents.repo_qa.state import RepoQAInput
from backend.core import bge_runtime, knowledge_base as kb, logger as log_module, reranker as rank_module
from backend.core.code_loader import make_chunk
from backend.core.reranker import BGEReranker
from backend.core.repo_access import failure


@pytest.fixture
def runtime(monkeypatch,tmp_path):
    events=[];controls=SimpleNamespace(fail=None,encode_hook=lambda:None)
    repo,user,session=uuid4(),uuid4(),uuid4()
    chunk=make_chunk(repo,"a"*40,"a.py","one",1,1,"def one(): return 1")
    settings=SimpleNamespace(bge_m3_model_path=tmp_path/'bge',reranker_model_path=tmp_path/'rank')
    monkeypatch.setattr(bge_runtime,'get_settings',lambda:settings)
    monkeypatch.setattr(rank_module,'get_settings',lambda:settings)
    monkeypatch.setattr(kb.BGEMEmbedder,'_instance',None)
    monkeypatch.setattr(BGEReranker,'_instance',None)
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(nn=SimpleNamespace(Sigmoid=lambda:None),
        cuda=SimpleNamespace(is_initialized=lambda:False)))
    def check(name):
        events.append(name)
        if controls.fail==name:raise RuntimeError('private model detail')
    tokenizer=SimpleNamespace(encode=lambda value,**kw:list(range(len(value))),decode=lambda value,**kw:'source',num_special_tokens_to_add=lambda **kw:4)
    def encoder(path):
        check('bge_load')
        def encode(values,**kw):
            check('encode');controls.encode_hook()
            assert kw['return_dense'] and kw['return_sparse'] and not kw['return_colbert_vecs']
            return {'dense_vecs':[[.1]*1024],'lexical_weights':[{'7':.5}]}
        return SimpleNamespace(model=object(),pool=None,tokenizer=tokenizer,encode=encode)
    def ranker(path):
        check('reranker_load')
        def predict(*args,**kw):check('rank');return [.95]
        return SimpleNamespace(model=object(),tokenizer=tokenizer,predict=predict)
    monkeypatch.setattr(kb.BGEMEmbedder,'_load_model',staticmethod(encoder))
    monkeypatch.setattr(BGEReranker,'_load_model',staticmethod(ranker))
    record=SimpleNamespace(index_status='ready',indexed_commit='a'*40,root_path=str(tmp_path))
    @contextmanager
    def locked(*args):yield SimpleNamespace(record=record)
    catalog=SimpleNamespace(settings=SimpleNamespace(repo_allowed_roots=[tmp_path],rag_relevance_threshold=.75),
        locked=locked,close=lambda:events.append('catalog_closed'))
    class Store:
        def hybrid_search(self,*args):check('hybrid');return [chunk]
        def exact_candidates(self,*args,**kw):return [chunk]
        def close(self):events.append('store_closed')
    monkeypatch.setattr(nodes,'get_catalog',lambda:catalog)
    monkeypatch.setattr(nodes,'GitRepository',lambda *args:SimpleNamespace(ensure_unchanged=lambda c:None,files=lambda c:{}))
    monkeypatch.setattr(nodes,'verify_chunk',lambda *args:None)
    monkeypatch.setattr(nodes,'KnowledgeBaseClient',Store)
    return SimpleNamespace(events=events,controls=controls,request=RepoQAInput(repo_id=repo,session_id=session,question='one?'),
        context=ExecutionContext(user_id=user,session_id=session,request_id=uuid4()))


def test_continuous_queries_reuse_both_original_singletons(runtime):
    one=nodes.prepare_retrieval(runtime.request,runtime.context)
    encoder,ranker=kb.BGEMEmbedder._instance,BGEReranker._instance
    two=nodes.prepare_retrieval(runtime.request,runtime.context)
    assert one['evidence_status']==two['evidence_status']=='sufficient'
    assert kb.BGEMEmbedder._instance is encoder and BGEReranker._instance is ranker
    assert runtime.events.count('bge_load')==runtime.events.count('reranker_load')==1
    assert runtime.events.count('encode')==runtime.events.count('rank')==2


def test_bug_locator_uses_the_same_cached_instances_as_repo_qa(runtime):
    from backend.agents.bug_locator import nodes as bug
    nodes.prepare_retrieval(runtime.request,runtime.context)
    assert bug.BGEMEmbedder.get_instance() is kb.BGEMEmbedder._instance
    assert bug.BGEReranker.get_instance() is BGEReranker._instance
    assert runtime.events.count('bge_load')==runtime.events.count('reranker_load')==1


@pytest.mark.parametrize('stage',['bge_load','encode','hybrid','reranker_load','rank'])
def test_failed_request_closes_connections_without_destroying_healthy_cache(runtime,stage):
    runtime.controls.fail=stage
    with pytest.raises(Exception,match='private model detail'):
        nodes.prepare_retrieval(runtime.request,runtime.context)
    assert 'store_closed' in runtime.events and 'catalog_closed' in runtime.events
    assert (kb.BGEMEmbedder._instance is not None)==(stage!='bge_load')
    assert (BGEReranker._instance is not None)==(stage=='rank')
    runtime.controls.fail=None
    assert nodes.prepare_retrieval(runtime.request,runtime.context)['evidence_status']=='sufficient'
    assert kb.BGEMEmbedder._instance is not None and BGEReranker._instance is not None


def test_concurrent_queries_serialize_and_do_not_duplicate_models(runtime):
    entered,proceed=threading.Event(),threading.Event()
    first=[True]
    def hold():
        if first[0]:first[0]=False;entered.set();assert proceed.wait(3)
    runtime.controls.encode_hook=hold
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(nodes.prepare_retrieval,runtime.request,runtime.context)
        try:
            assert entered.wait(3)
            two=pool.submit(nodes.prepare_retrieval,runtime.request,runtime.context)
            assert not two.done()
        finally:proceed.set()
        assert one.result(timeout=5)['evidence_status']==two.result(timeout=5)['evidence_status']=='sufficient'
    assert runtime.events.count('bge_load')==runtime.events.count('reranker_load')==1


@pytest.mark.asyncio
async def test_cached_models_release_only_at_explicit_shutdown(runtime):
    from backend.main import close_local_models_if_loaded
    nodes.prepare_retrieval(runtime.request,runtime.context)
    encoder,ranker=kb.BGEMEmbedder._instance._model,BGEReranker._instance._model
    await close_local_models_if_loaded()
    assert kb.BGEMEmbedder._instance is BGEReranker._instance is None
    assert encoder.model is ranker.model is None


def test_resource_failure_log_keeps_task_traceback_and_redacts_secrets(monkeypatch, caplog):
    from backend.core.resources import logged_phase
    monkeypatch.delitem(sys.modules,"torch",raising=False)
    output=io.StringIO();handler=logging.StreamHandler(output)
    handler.setFormatter(log_module.SensitiveFormatter("%(request_id)s %(message)s"))
    logger=logging.getLogger("backend.agents.repo_qa.resources")
    monkeypatch.setattr(logger,"handlers",[handler])
    monkeypatch.setattr(logger,"propagate",False)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        assert not logger.isEnabledFor(logging.INFO)  # Prime the old disabled-level cache first.
        with caplog.at_level(logging.INFO, logger=logger.name):
            with pytest.raises(Exception):
                with logged_phase("reranker_load","task-proof"):
                    raise RuntimeError("CUDA out of memory; password=hidden-value Authorization: Bearer hidden-header")
        assert not logger.isEnabledFor(logging.INFO)
    text=output.getvalue()
    assert "task-proof" in text and "reranker_load" in text and "Traceback" in text
    assert "CUDA out of memory" in text and "ram_available_mib" in text and "cuda_allocated_mib" in text
    assert "hidden-value" not in text and "hidden-header" not in text

