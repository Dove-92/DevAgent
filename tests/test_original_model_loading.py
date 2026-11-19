"""Standard local constructors, device selection and real-error propagation; offline only."""
import sys
from types import ModuleType, SimpleNamespace
import psutil
import pytest
from backend.core import bge_runtime as bge, reranker as rank


def torch_stub(cuda=True):
    def forbidden(*args):raise AssertionError('No invented VRAM threshold')
    return SimpleNamespace(float16='fp16',set_num_threads=lambda value:None,
        cuda=SimpleNamespace(is_available=lambda:cuda,mem_get_info=forbidden))


def weights(tmp_path):
    for name in ['pytorch_model.bin','sparse_linear.pt','colbert_linear.pt','config.json','tokenizer_config.json']:
        (tmp_path/name).touch()
    return str(tmp_path)


def flag_modules(monkeypatch,runner,constructor):
    names=['FlagEmbedding','FlagEmbedding.finetune','FlagEmbedding.finetune.embedder',
        'FlagEmbedding.finetune.embedder.encoder_only','FlagEmbedding.finetune.embedder.encoder_only.m3']
    modules={name:ModuleType(name) for name in names}
    for name,value in modules.items():
        monkeypatch.setitem(sys.modules,name,value)
        if '.' in name:setattr(modules[name.rsplit('.',1)[0]],name.rsplit('.',1)[1],value)
    modules[names[-1]].runner=runner
    modules['FlagEmbedding'].BGEM3FlagModel=constructor


@pytest.mark.parametrize('cuda',[True,False])
def test_bge_uses_one_standard_construction_without_resource_gates(tmp_path,monkeypatch,cuda):
    calls=[];standard=SimpleNamespace(from_pretrained=lambda *a,**kw:calls.append((a,kw)) or 'model')
    runner=SimpleNamespace(AutoModel=standard)
    dtype='fp16' if cuda else 'fp32';device='cuda:0' if cuda else 'cpu'
    def flag(path,**kw):
        assert kw=={'use_fp16':cuda,'devices':device,'trust_remote_code':False}
        return runner.AutoModel.from_pretrained(path,dtype=dtype)
    flag_modules(monkeypatch,runner,flag)
    monkeypatch.setitem(sys.modules,'torch',torch_stub(cuda))
    monkeypatch.setattr(psutil,'virtual_memory',lambda:pytest.fail('No host RAM gate in model construction'))
    path=weights(tmp_path)
    assert bge.BGEMEmbedder._load_model(path)=='model'
    expected={'torch_dtype':dtype,'local_files_only':True,'low_cpu_mem_usage':True}
    if cuda:expected['device_map']={'':'cuda:0'}
    assert calls==[((path,),expected)] and runner.AutoModel is standard


@pytest.mark.parametrize('cuda',[True,False])
def test_reranker_direct_constructor_has_no_resource_threshold(monkeypatch,cuda):
    calls=[]
    monkeypatch.setitem(sys.modules,'torch',torch_stub(cuda))
    monkeypatch.setitem(sys.modules,'sentence_transformers',SimpleNamespace(CrossEncoder=lambda *a,**kw:calls.append((a,kw)) or 'ranker'))
    monkeypatch.setattr(psutil,'virtual_memory',lambda:pytest.fail('No host RAM gate in model construction'))
    assert rank.BGEReranker._load_model('local')=='ranker'
    args,kw=calls[0]
    assert args==('local',) and kw['device']==('cuda:0' if cuda else 'cpu') and kw['local_files_only']
    assert kw['max_length']==512 and kw['trust_remote_code'] is False
    expected={'low_cpu_mem_usage':True}
    if cuda:expected.update(torch_dtype='fp16',device_map={'':'cuda:0'})
    assert kw['automodel_args']==expected


@pytest.mark.parametrize('kind',['bge','reranker'])
def test_native_loader_error_is_not_replaced_by_custom_resource_error(tmp_path,monkeypatch,kind):
    error=RuntimeError('CUDA out of memory: controlled loader failure')
    def fail(*a,**kw):raise error
    monkeypatch.setitem(sys.modules,'torch',torch_stub())
    runner=SimpleNamespace(AutoModel=SimpleNamespace(from_pretrained=fail))
    original=runner.AutoModel
    flag_modules(monkeypatch,runner,lambda path,**kw:runner.AutoModel.from_pretrained(path,dtype='fp16'))
    monkeypatch.setitem(sys.modules,'sentence_transformers',SimpleNamespace(CrossEncoder=fail))
    with pytest.raises(RuntimeError) as exc:
        (bge.BGEMEmbedder if kind=='bge' else rank.BGEReranker)._load_model(weights(tmp_path))
    assert exc.value is error and runner.AutoModel is original
