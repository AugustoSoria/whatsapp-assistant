"""multilingual-e5-small on ONNX Runtime: same model as with PyTorch, in a fraction of the memory."""

from pathlib import Path

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from app.config import get_settings

MAX_TOKENS = 512


def model_file(filename: str) -> Path:
    """
    Path of a model file, downloaded only if it is missing. A file that is there is read as it is, with no
    call to the Hub library: that call writes lock files, and in the image the model folder is read-only.
    The folder is per revision (see Settings.embedding_dir), and a download only appears there once complete.
    """
    settings = get_settings()
    path = settings.embedding_dir / filename
    if path.is_file():
        return path
    return Path(hf_hub_download(
        settings.embedding_repo, filename, revision=settings.embedding_revision, local_dir=settings.embedding_dir
    ))


class E5Embedder:
    def __init__(self) -> None:
        settings = get_settings()

        self._tokenizer = Tokenizer.from_file(str(model_file("tokenizer.json")))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        options = ort.SessionOptions()
        options.enable_cpu_mem_arena = False  # trades a little speed for memory that is given back
        self._session = ort.InferenceSession(
            str(model_file(settings.embedding_file)), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def _embed(self, text: str) -> np.ndarray:
        # One text at a time: no padding, so a text always gets the same vector.
        encoding = self._tokenizer.encode(text)
        ids = np.array([encoding.ids], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)}
        hidden = self._session.run(None, {k: v for k, v in feeds.items() if k in self._inputs})[0]
        vector = hidden[0].mean(axis=0)
        return vector / np.linalg.norm(vector)

    # E5 models expect these prefixes.
    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return np.stack([self._embed(f"passage: {t}") for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed(f"query: {text}")
