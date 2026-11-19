"""CrossEncoder ranking adapted from EduAgent and DevDocsRAG's scored retrieval."""

import math
from dataclasses import dataclass

from backend.core.code_loader import CodeChunk
from backend.core.knowledge_base import MODEL_LOCK, inference_device, offline
from backend.core.repo_access import failure
from backend.config import get_settings


@dataclass(frozen=True)
class RankedDocument:
    chunk: CodeChunk
    score: float
    prefix_windowed: bool


class BGEReranker:
    _instance = None

    def __init__(self, settings):
        self.path = str(settings.reranker_model_path)
        self._model = self._load_model(self.path)

    @staticmethod
    def _load_model(path):
        offline()
        import torch
        device = inference_device(torch)
        from sentence_transformers import CrossEncoder
        arguments = {"low_cpu_mem_usage": True}
        if device != "cpu":
            arguments.update(torch_dtype=torch.float16, device_map={"": device})
        return CrossEncoder(path, device=device, max_length=512, trust_remote_code=False,
            local_files_only=True, automodel_args=arguments)

    @classmethod
    def get_instance(cls):
        with MODEL_LOCK:
            settings = get_settings()
            if cls._instance is None: cls._instance = cls(settings)
            elif cls._instance.path != str(settings.reranker_model_path):
                raise failure("MODEL_CONFIG_CHANGED", "Restart before switching local model paths.")
            return cls._instance

    def rerank_with_confidence(self, query: str, documents: list[CodeChunk], top_k=5, *, batch_size=4):
        if not documents:
            return [], None
        with MODEL_LOCK:
            tokenizer = self._model.tokenizer
            q = tokenizer.encode(query, add_special_tokens=False)
            if len(q) > 192:
                raise failure("QUERY_TOKEN_LIMIT", "Shorten the question to at most 192 reranker tokens.")
            budget = 512 - len(q) - tokenizer.num_special_tokens_to_add(pair=True)
            pairs, flags = [], []
            for chunk in documents:
                tokens = tokenizer.encode(chunk.content, add_special_tokens=False)
                flags.append(len(tokens) > budget)
                content = tokenizer.decode(tokens[:budget], skip_special_tokens=True)
                pairs.append((query, content))
            import torch
            values = self._model.predict(pairs, batch_size=batch_size, show_progress_bar=False, activation_fct=torch.nn.Sigmoid())
            scores = [float(v) for v in values]
            if len(scores) != len(documents) or not all(math.isfinite(v) and 0 <= v <= 1 for v in scores):
                raise failure("INVALID_RERANK", "Reranker returned invalid scores.")
            from backend.core.logger import get_logger
            get_logger(__name__).info("rag.rerank_scores", candidates=[{
                "id": chunk.id, "file_path": chunk.source.file_path, "symbol": chunk.source.symbol,
                "start_line": chunk.source.start_line, "end_line": chunk.source.end_line,
                "score": score, "prefix_windowed": flag} for chunk,score,flag in zip(documents,scores,flags)])
            ranked = sorted([RankedDocument(c, s, f) for c, s, f in zip(documents, scores, flags)],
                            key=lambda r: (-r.score, r.chunk.id))[:top_k]
            return ranked, ranked[0].score
