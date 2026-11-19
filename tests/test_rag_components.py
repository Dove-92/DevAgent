from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core import knowledge_base as kb
from backend.core.code_loader import make_chunk
from backend.core.repo_access import RepositoryError
from backend.core.reranker import BGEReranker


def test_dense_sparse_native_types_and_dimension_validation():
    embedder = object.__new__(kb.BGEMEmbedder)
    embedder._model = SimpleNamespace(tokenizer=SimpleNamespace(encode=lambda value, **kw: [1, 2]),
        encode=lambda values, **kw: {"dense_vecs": [[1.0] * 1024 for _ in values], "lexical_weights": [{"2": 0.3} for _ in values]})
    dense, sparse = embedder.encode(["hello"])
    assert len(dense[0]) == 1024 and type(dense[0][0]) is float and type(next(iter(sparse[0]))) is int
    embedder._model.encode = lambda values, **kw: {"dense_vecs": [[1]], "lexical_weights": [{"2": .3}]}
    with pytest.raises(RepositoryError): embedder.encode(["bad"])


def test_dtype_compatibility_is_local_and_restored_even_on_failure():
    calls = []
    original = SimpleNamespace(from_pretrained=lambda *a, **kw: calls.append(kw))
    runner = SimpleNamespace(AutoModel=original)
    with pytest.raises(RuntimeError):
        with kb.dtype_compatibility(runner):
            runner.AutoModel.from_pretrained("local", dtype="float32")
            assert runner.AutoModel is not original
            raise RuntimeError("fixture")
    assert runner.AutoModel is original
    assert calls == [{"torch_dtype": "float32", "local_files_only": True, "low_cpu_mem_usage": True}]


def test_gpu_dtype_adapter_uses_standard_loader_and_restores_binding():
    calls = []
    original = SimpleNamespace(from_pretrained=lambda *a, **kw: calls.append(kw))
    runner = SimpleNamespace(AutoModel=original)
    with kb.dtype_compatibility(runner, device="cuda:0"):
        runner.AutoModel.from_pretrained("local", dtype="float16")
    assert calls[0]["device_map"] == {"": "cuda:0"}
    assert calls[0]["torch_dtype"] == "float16" and calls[0]["local_files_only"]
    assert runner.AutoModel is original


def test_device_selection_uses_cuda_availability_without_vram_threshold():
    def no_probe(*args):raise AssertionError('Device selection must not impose a VRAM threshold')
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, mem_get_info=no_probe))
    assert kb.inference_device(torch) == "cuda:0"
    torch.cuda.is_available=lambda:False
    assert kb.inference_device(torch)=='cpu'


def test_scoped_filter_cannot_be_empty_or_injected():
    identity = uuid4()
    assert kb.scope_filter(identity, "a" * 40) == f'repository == "{identity}" and commit == "'+"a"*40+'"'
    with pytest.raises(ValueError): kb.scope_filter('" or true')
    with pytest.raises(ValueError): kb.scope_filter(identity, "main")


def test_hybrid_requests_share_scope_and_original_dense_sparse_algorithms():
    class Client:
        def describe_collection(self, name):
            return {"fields": [{"name": k, "params": {"dim": 1024}} for k in kb.FIELDS + ["embedding", "sparse_embedding"]]}
        def load_collection(self, *a, **kw): pass
        def hybrid_search(self, **kwargs): self.search = kwargs; return [[]]
        def delete(self, **kwargs): self.deletion = kwargs
        def close(self): pass
    client = Client()
    store = kb.KnowledgeBaseClient(SimpleNamespace(milvus_collection="devagent_code"), client=client)
    identity = uuid4()
    assert store.hybrid_search(identity, "a" * 40, [0.0] * 1024, {1: .5}) == []
    requests = client.search["reqs"]
    assert len(requests) == 2 and requests[0].expr == requests[1].expr == kb.scope_filter(identity, "a" * 40)
    assert requests[0].anns_field == "embedding" and requests[1].anns_field == "sparse_embedding"
    store.delete_repository(identity)
    assert client.deletion["collection_name"] == "devagent_code" and client.deletion["filter"] == kb.scope_filter(identity)


def test_rerank_original_query_token_pair_budget_and_single_candidate_scoring():
    calls = []
    tokenizer = SimpleNamespace(encode=lambda text, **kw: list(map(ord, text)), decode=lambda ids, **kw: "".join(map(chr, ids)), num_special_tokens_to_add=lambda **kw: 4)
    model = SimpleNamespace(tokenizer=tokenizer, predict=lambda pairs, **kw: calls.extend(pairs) or [.9] * len(pairs))
    reranker = object.__new__(BGEReranker)
    reranker._model = model
    chunk = make_chunk(uuid4(), "a" * 40, "a.py", "f", 1, 1, "x" * 1000)
    ranked, score = reranker.rerank_with_confidence("original", [chunk])
    assert score == .9 and ranked[0].prefix_windowed and ranked[0].chunk.content == "x" * 1000
    assert calls[0][0] == "original" and len(calls[0][0]) + len(calls[0][1]) + 4 == 512
    with pytest.raises(RepositoryError): reranker.rerank_with_confidence("q" * 193, [chunk])
