"""Embedding providers (EMBEDDER_PROVIDER=hashing|fastembed) and the store that keeps their vectors apart.

`HashingEmbedder` needs no download and gives the same vector on every machine, which is what CI needs. It compares
spelling, not meaning: to it, "refund" and "money back" have nothing in common. `FastEmbedEmbedder` is a real sentence
encoder (BAAI/bge-small-en-v1.5, 384 dimensions) that runs on the CPU through ONNX Runtime.

Vectors of two embedders must never be compared. The store carries the name of the embedder that filled it, and the
service refuses to start on a store that another one made.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import math
import os
import threading
from array import array
from collections.abc import Sequence
from operator import mul
from pathlib import Path
from typing import Any, Protocol

from metricpilot.core.errors import ConfigError
from metricpilot.core.jsonutil import sha256_hex
from metricpilot.semantic.text import terms
from metricpilot.settings import Settings

DIMENSIONS = 384
# What the model card of the BGE v1.5 English models asks for: queries carry this sentence, passages do not.
_BGE_QUERY = "Represent this sentence for searching relevant passages: "

Vector = list[float]


class EmbedderMismatchError(ConfigError):
    code = "embedder_mismatch"


class Embedder(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def similar_from(self) -> float:
        """The cosine from which two questions count as alike. Every model has its own scale."""

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        """Unit vectors of passages."""

    def embed_query(self, text: str) -> Vector:
        """The unit vector of a question. Some models encode questions differently from passages."""


def _unit(vector: Vector) -> Vector:
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm else vector


def dot(left: Vector, right: Vector) -> float:
    """Cosine similarity, because every vector here has length one.

    `math.sumprod` would be twice as fast. It also rounds differently, which reorders ties, and the published ranks
    are compared one by one.
    """
    if len(left) != len(right):
        raise ValueError(f"vectors of {len(left)} and {len(right)} dimensions cannot be compared")
    return float(sum(map(mul, left, right)))


class HashingEmbedder:
    """Signed feature hashing of word stems, word pairs and character trigrams."""

    name = f"hashing-v1-{DIMENSIONS}"
    similar_from = 0.55

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> Vector:
        vector = [0.0] * DIMENSIONS
        words = terms(text)
        features = [(f"w:{word}", 1.0) for word in words]
        features += [(f"p:{left} {right}", 0.5) for left, right in itertools.pairwise(words)]
        for word in words:
            padded = f"#{word}#"
            features += [(f"c:{padded[i : i + 3]}", 0.25) for i in range(len(padded) - 2)]
        for feature, weight in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            vector[int.from_bytes(digest[:4], "big") % DIMENSIONS] += weight if digest[4] & 1 else -weight
        return _unit(vector)


class FastEmbedEmbedder:
    """The model loads on first use, so building the application never downloads anything."""

    similar_from = 0.80

    def __init__(self, model_name: str, *, cache_dir: Path | None = None, model: Any = None) -> None:
        self._model_name, self._cache_dir, self._model = model_name, cache_dir, model
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return f"fastembed:{self._model_name}"

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed import TextEmbedding
                except ImportError as exc:
                    raise ConfigError(
                        "EMBEDDER_PROVIDER=fastembed needs: pip install 'metricpilot[neural]'"
                    ) from exc
                known = {item["model"]: item for item in TextEmbedding.list_supported_models()}
                if self._model_name not in known or int(known[self._model_name]["dim"]) != DIMENSIONS:
                    raise ConfigError(
                        f"fastembed has no {DIMENSIONS}-dimensional model called {self._model_name}"
                    )
                self._model = TextEmbedding(self._model_name, cache_dir=str(self._cache_dir or "") or None)
        return self._model

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        return [_unit([float(value) for value in vector]) for vector in self._load().embed(list(texts))]

    def embed_query(self, text: str) -> Vector:
        prefix = _BGE_QUERY if self._model_name.startswith("BAAI/bge-") else ""
        return self.embed([prefix + text])[0]


class VectorStore:
    """Vectors by content hash. A changed description has a new hash, so there is nothing to invalidate."""

    def __init__(self, embedder: Embedder, path: Path | None = None) -> None:
        self._embedder, self._path = embedder, path
        self._vectors: dict[str, Vector] = {}
        self._lock = threading.Lock()
        if path is not None and path.is_file():
            self._read(path)

    def _read(self, path: Path) -> None:
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            made_by, vectors = str(stored["embedder"]), dict(stored["vectors"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ConfigError(f"{path} is not a vector store; delete it to build a new one") from exc
        if made_by != self._embedder.name:
            raise EmbedderMismatchError(
                f"{path.name} holds vectors of {made_by}, but the active embedder is {self._embedder.name}. "
                "Their distances mean nothing to each other. "
                "Run `python -m scripts.index_catalog --rebuild`, or switch EMBEDDER_PROVIDER back."
            )
        self._vectors = {key: array("f", base64.b64decode(text)).tolist() for key, text in vectors.items()}

    def vectors(self, texts: Sequence[str]) -> list[Vector]:
        keys = [sha256_hex(text) for text in texts]
        with self._lock:
            missing = {key: text for key, text in zip(keys, texts, strict=True) if key not in self._vectors}
            if missing:
                self._vectors |= zip(missing, self._embedder.embed(list(missing.values())), strict=True)
            return [self._vectors[key] for key in keys]

    def save(self, texts: Sequence[str]) -> None:
        """Keep the vectors of these texts and no others: the catalog, never what somebody asked."""
        if self._path is None:
            return
        vectors = {
            sha256_hex(text): base64.b64encode(array("f", vector).tobytes()).decode()
            for text, vector in zip(texts, self.vectors(texts), strict=True)
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        partial = self._path.with_suffix(f".{os.getpid()}.tmp")
        partial.write_text(
            json.dumps({"embedder": self._embedder.name, "vectors": vectors}), encoding="utf-8"
        )
        partial.replace(self._path)


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedder_provider == "fastembed":
        return FastEmbedEmbedder(settings.embedder_model, cache_dir=settings.model_cache_dir)
    return HashingEmbedder()
