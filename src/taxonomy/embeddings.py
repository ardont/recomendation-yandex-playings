"""Pinned multilingual MiniLM embeddings with local CPU inference."""

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer


MODEL_REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
MODEL_FILE = "onnx/model_quint8_avx2.onnx"
MODEL_VERSION = f"{MODEL_REPO}@{MODEL_REVISION}:{MODEL_FILE}:mean-l2-single-v1"
MAX_TOKENS = 128
DIMENSIONS = 384
SENTENCES = re.compile(r"(?<=[.!?…])\s+|[\r\n]+")


class MiniLMEncoder:
    def __init__(self, cache: Path, offline: bool = False):
        def model_file(name):
            return hf_hub_download(
                MODEL_REPO, name, revision=MODEL_REVISION,
                local_files_only=offline, token=False,
            )

        self.tokenizer = Tokenizer.from_file(model_file("tokenizer.json"))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.weights = model_file(MODEL_FILE)
        self.session = None
        self.cache = cache
        cache.parent.mkdir(parents=True, exist_ok=True)

    def chunks(self, text):
        """Yield sentences and overlapping token windows as original text spans."""
        payload = MAX_TOKENS - self.tokenizer.num_special_tokens_to_add(False) - 4
        for raw in SENTENCES.split(text):
            sentence = raw.strip()
            if not sentence:
                continue
            offsets = self.tokenizer.encode(sentence, add_special_tokens=False).offsets
            if len(offsets) <= payload:
                yield sentence
                continue
            for start in range(0, len(offsets), payload - 20):
                end = min(start + payload, len(offsets))
                yield sentence[offsets[start][0]:offsets[end - 1][1]].strip()
                if end == len(offsets):
                    break

    def encode(self, texts):
        if not texts:
            return np.empty((0, DIMENSIONS), dtype=np.float32)

        keys = {
            value: hashlib.sha256(f"{MODEL_VERSION}\0{value}".encode()).digest()
            for value in texts
        }
        vectors = {}
        with closing(sqlite3.connect(self.cache, timeout=30)) as cache, cache:
            cache.execute("CREATE TABLE IF NOT EXISTS embeddings (key BLOB PRIMARY KEY, vector BLOB)")
            for value, key in keys.items():
                row = cache.execute("SELECT vector FROM embeddings WHERE key = ?", (key,)).fetchone()
                if row and len(row[0]) == DIMENSIONS * 4:
                    vectors[value] = np.frombuffer(row[0], dtype="<f4")
            missing = [value for value in keys if value not in vectors]
            # Dynamic ONNX quantization depends on batch contents. Encode each span
            # independently so a partially populated cache gives the same values.
            for value in missing:
                vectors[value] = self._embed(value)
            cache.executemany(
                "INSERT OR REPLACE INTO embeddings VALUES (?, ?)",
                [(keys[value], vectors[value].astype("<f4", copy=False).tobytes()) for value in missing],
            )
        return np.stack([vectors[value] for value in texts])

    def _embed(self, text):
        if self.session is None:
            options = ort.SessionOptions()
            options.intra_op_num_threads = 4
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(
                self.weights, sess_options=options, providers=["CPUExecutionProvider"]
            )

        token_ids = self.tokenizer.encode(text).ids
        if len(token_ids) > MAX_TOKENS:
            token_ids = token_ids[:MAX_TOKENS - 1] + token_ids[-1:]
        ids = np.asarray([token_ids], dtype=np.int64)
        inputs = {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "token_type_ids": np.zeros_like(ids),
        }
        hidden = self.session.run(None, {
            node.name: inputs[node.name] for node in self.session.get_inputs()
        })[0]
        pooled = hidden[0].mean(axis=0)
        norm = np.linalg.norm(pooled)
        if pooled.shape != (DIMENSIONS,) or not np.isfinite(norm) or norm <= 0:
            raise ValueError("MiniLM выдала некорректные эмбеддинги")
        return (pooled / norm).astype(np.float32)
