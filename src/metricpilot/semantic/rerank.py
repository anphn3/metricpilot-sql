"""Second-stage ranking (RERANKER_PROVIDER=keyword|cross_encoder|none).

A reranker reorders candidates that were ranked from the reader's own view of the catalog. It cannot add one.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from metricpilot.core.errors import ConfigError
from metricpilot.semantic.text import terms
from metricpilot.settings import Settings


class Reranker(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def depth(self) -> int:
        """How many of the best candidates it looks at. The rest keep their order behind them."""

    def scores(
        self, question: str, texts: Sequence[str], fused: Sequence[float], idf: Mapping[str, float]
    ) -> list[float]:
        """One score per candidate; higher is better."""


class KeywordReranker:
    """The fused score, mixed with the share of the question's rare words that the candidate contains."""

    name = "keyword-coverage-v1"
    depth = 40

    def scores(
        self, question: str, texts: Sequence[str], fused: Sequence[float], idf: Mapping[str, float]
    ) -> list[float]:
        wanted = {word: idf[word] for word in terms(question) if word in idf}
        total, top = sum(wanted.values()), max(fused, default=0.0)
        result = []
        for text, score in zip(texts, fused, strict=True):
            covered = sum(wanted[word] for word in set(terms(text)) & set(wanted))
            result.append(0.6 * score / top + 0.4 * (covered / total if total else 0.0) if top else 0.0)
        return result


class CrossEncoderReranker:
    """Reads the question and a candidate together (Xenova/ms-marco-MiniLM-L-6-v2, ONNX on the CPU)."""

    depth = 20

    def __init__(self, model_name: str, *, cache_dir: Path | None = None, model: Any = None) -> None:
        self._model_name, self._cache_dir, self._model = model_name, cache_dir, model
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return f"cross-encoder:{self._model_name}"

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed.rerank.cross_encoder import TextCrossEncoder
                except ImportError as exc:
                    raise ConfigError(
                        "RERANKER_PROVIDER=cross_encoder needs: pip install 'metricpilot[neural]'"
                    ) from exc
                if self._model_name not in {
                    item["model"] for item in TextCrossEncoder.list_supported_models()
                }:
                    raise ConfigError(f"fastembed has no cross-encoder called {self._model_name}")
                self._model = TextCrossEncoder(self._model_name, cache_dir=str(self._cache_dir or "") or None)
        return self._model

    def scores(
        self, question: str, texts: Sequence[str], fused: Sequence[float], idf: Mapping[str, float]
    ) -> list[float]:
        return [float(score) for score in self._load().rerank(question, list(texts))]


def build_reranker(settings: Settings) -> Reranker | None:
    if settings.reranker_provider == "cross_encoder":
        return CrossEncoderReranker(settings.reranker_model, cache_dir=settings.model_cache_dir)
    return KeywordReranker() if settings.reranker_provider == "keyword" else None
