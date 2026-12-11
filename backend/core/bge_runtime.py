"""Process-scoped lazy BGE model singleton with local-only paths and dtype compatibility."""
import math
import os
from pathlib import Path
from contextlib import contextmanager
from threading import RLock
from backend.core.repo_errors import failure

MODEL_LOCK = RLock()

def get_settings():
    from backend.config import get_settings as read_settings
    return read_settings()

def offline():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")


def inference_device(torch):
    return "cuda:0" if torch.cuda.is_available() else "cpu"


@contextmanager
def dtype_compatibility(runner, *, device=None):
    original = runner.AutoModel
    class LocalAutoModel:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            kwargs["torch_dtype"] = kwargs.pop("dtype", None)
            kwargs.update(local_files_only=True, low_cpu_mem_usage=True)
            if device is not None:
                kwargs["device_map"] = {"": device}
            return original.from_pretrained(*args, **kwargs)
    runner.AutoModel = LocalAutoModel
    try:
        yield
    finally:
        runner.AutoModel = original


class BGEMEmbedder:
    _instance = None

    def __init__(self, settings):
        self.path = str(settings.bge_m3_model_path)
        with MODEL_LOCK:
            self._model = self._load_model(self.path)

    @staticmethod
    def _load_model(path):
        offline()
        if not Path(path).is_absolute() or not all((Path(path) / p).is_file() for p in
                ("pytorch_model.bin", "sparse_linear.pt", "colbert_linear.pt", "config.json", "tokenizer_config.json")):
            raise failure("MODEL_UNAVAILABLE", "Complete local BGE-M3 weights and projection heads are required.")
        import torch
        device = inference_device(torch)
        from FlagEmbedding import BGEM3FlagModel
        from FlagEmbedding.finetune.embedder.encoder_only.m3 import runner
        if device == "cpu":
            torch.set_num_threads(min(4, os.cpu_count() or 1))
        # Both devices use one standard construction, adapting the installed dtype API once.
        with dtype_compatibility(runner, device=device if device != "cpu" else None):
            return BGEM3FlagModel(path, use_fp16=device != "cpu", devices=device, trust_remote_code=False)

    @classmethod
    def get_instance(cls):
        with MODEL_LOCK:
            settings = get_settings()
            if cls._instance is None:
                cls._instance = cls(settings)
            elif cls._instance.path != str(settings.bge_m3_model_path):
                raise failure("MODEL_CONFIG_CHANGED", "Restart before switching local model paths.")
            return cls._instance

    @property
    def tokenizer(self):
        return self._model.tokenizer

    def encode(self, texts, batch_size=1):
        with MODEL_LOCK:
            if any(len(self.tokenizer.encode(t, add_special_tokens=True)) > 8192 for t in texts):
                raise failure("TOKEN_LIMIT", "Source/query exceeds the BGE-M3 token budget; no silent truncation.")
            output = self._model.encode(texts, batch_size=batch_size, max_length=8192,
                return_dense=True, return_sparse=True, return_colbert_vecs=False)
            dense = [[float(v) for v in row] for row in output["dense_vecs"]]
            sparse = [{int(k): float(v) for k, v in row.items()} for row in output["lexical_weights"]]
            if len(dense) != len(texts) or len(sparse) != len(texts):
                raise failure("INVALID_EMBEDDING", "Embedding output count mismatch.")
            for d, s in zip(dense, sparse):
                if len(d) != 1024 or not all(math.isfinite(v) for v in d) or not s or not all(k >= 0 and math.isfinite(v) and v > 0 for k, v in s.items()):
                    raise failure("INVALID_EMBEDDING", "Invalid dense/sparse output.")
            return dense, sparse

    def encode_query(self, question):
        dense, sparse = self.encode([question], batch_size=1)
        return dense[0], sparse[0]

