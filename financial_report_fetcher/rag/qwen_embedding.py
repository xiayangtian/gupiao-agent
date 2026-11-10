"""Local-only Qwen3 embedding with distinct document and query contracts."""
import math
import threading

MODEL_ID = 'Qwen/Qwen3-Embedding-0.6B'
MODEL_REVISION = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
QUERY_INSTRUCTION = 'Given a financial report question, retrieve relevant passages that answer the question'
DIMENSION = 1024


class QwenEmbedder:
    def __init__(self, model_path: str, *, model_factory=None, device='auto', batch_size=4, max_length=2048):
        if device not in ('auto', 'cpu', 'mps') or type(batch_size) is not int or batch_size < 1:
            raise ValueError('invalid embedding configuration')
        if type(max_length) is not int or not 1 <= max_length <= 32768:
            raise ValueError('invalid embedding configuration')
        self.model_path, self.device = model_path, device
        self.batch_size, self.max_length = batch_size, max_length
        self._factory, self._model = model_factory, None
        self._lock = threading.RLock()
        self._probe_complete = False
        self.state = 'available'

    def _load(self):
        if self._model is None:
            factory = self._factory
            device = self.device
            if factory is None:
                from .model_assets import verify_qwen_model
                verify_qwen_model(self.model_path)
                from sentence_transformers import SentenceTransformer
                factory = SentenceTransformer
            if device == 'auto':
                import torch
                device = 'mps' if torch.backends.mps.is_available() else 'cpu'
            model = factory(self.model_path, device=device, local_files_only=True, trust_remote_code=False)
            model.max_seq_length = self.max_length
            self._model = model
        return self._model

    def _encode(self, texts):
        if not isinstance(texts, list) or not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError('invalid embedding input')
        with self._lock:
            self.state = 'loading'
            try:
                model = self._load()
                kwargs = dict(batch_size=self.batch_size, normalize_embeddings=True,
                              convert_to_numpy=True, show_progress_bar=False)
                if not self._probe_complete:
                    self._validate(model.encode(['Synthetic embedding validation.'], **kwargs), 1)
                    self._probe_complete = True
                result = self._validate(model.encode(texts, **kwargs), len(texts))
            except Exception:
                self.state = 'error'
                raise
            self.state = 'ready'
            return result

    @staticmethod
    def _validate(vectors, count):
        if len(vectors) != count:
            raise ValueError('invalid embedding output')
        result = []
        for vector in vectors:
            try:
                values = [float(x) for x in vector]
                norm = math.sqrt(sum(x*x for x in values))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError('invalid embedding output') from exc
            if len(values) != DIMENSION or not all(math.isfinite(x) for x in values) or not math.isfinite(norm) or norm <= 0:
                raise ValueError('invalid embedding output')
            result.append([value / norm for value in values])
        return result

    def embed_documents(self, texts):
        return self._encode(texts)

    def embed(self, texts):
        return self.embed_documents(texts)

    def embed_query(self, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError('invalid embedding input')
        return self._encode([f'Instruct: {QUERY_INSTRUCTION}\nQuery: {text}'])[0]
