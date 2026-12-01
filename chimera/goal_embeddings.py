"""Optional local-only Ollama embeddings for project goal reranking.

The client never starts Ollama, pulls models, or contacts a non-loopback host.
The operator must configure a model that is already installed in their local
Ollama runtime. Any failure is handled by AgentRuntime's lexical fallback.
"""
from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
from typing import Any


DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}\Z")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are disabled for local embedding requests", headers, fp
        )


class OllamaEmbeddingClient:
    """Small stdlib-only client for the local Ollama /api/embed endpoint."""

    def __init__(self, base_url: str = DEFAULT_OLLAMA_BASE_URL, opener=None):
        normalized = str(base_url or "").rstrip("/")
        if normalized != DEFAULT_OLLAMA_BASE_URL:
            raise ValueError("goal embeddings are restricted to local Ollama at 127.0.0.1:11434")
        self.base_url = normalized
        # Bypass user-configured HTTP proxies so this local-only path cannot
        # route embedding inputs through a remote proxy.
        self._open = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
        ).open

    @staticmethod
    def _model_name(value: str) -> str:
        if not isinstance(value, str) or not _MODEL_NAME.fullmatch(value.strip()):
            raise ValueError("embedding model must be a valid local Ollama model name")
        return value.strip()

    @staticmethod
    def _decode_response(response) -> dict[str, Any]:
        try:
            data = response.read(2_000_000)
            payload = json.loads(data.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Ollama returned an invalid JSON response.") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Ollama returned an unexpected response shape.")
        return payload

    def _installed_models(self) -> set[str]:
        request = urllib.request.Request(
            self.base_url + "/api/tags",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with self._open(request, timeout=5.0) as response:
                payload = self._decode_response(response)
        except (OSError, urllib.error.URLError) as exc:
            raise RuntimeError("Local Ollama is not reachable; lexical goal retrieval remains available.") from exc
        models = payload.get("models")
        if not isinstance(models, list):
            raise RuntimeError("Local Ollama model inventory is malformed.")
        names = {
            item.get("name")
            for item in models
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
        return names

    def embed_many(self, model_name: str, texts: list[str]) -> list[list[float]]:
        model_name = self._model_name(model_name)
        if not isinstance(texts, list) or not 1 <= len(texts) <= 32:
            raise ValueError("embedding input must contain between 1 and 32 texts")
        cleaned = []
        total_chars = 0
        for value in texts:
            if not isinstance(value, str) or not value.strip() or len(value) > 8000:
                raise ValueError("each embedding input must contain 1 to 8000 characters")
            cleaned.append(value.strip())
            total_chars += len(value)
        if total_chars > 50000:
            raise ValueError("combined embedding input exceeds 50000 characters")

        installed = self._installed_models()
        available = model_name in installed or (
            ":" not in model_name and model_name + ":latest" in installed
        )
        if not available:
            raise RuntimeError(
                f"Embedding model '{model_name}' is not installed in local Ollama. "
                "Chimera will not download it."
            )

        body = json.dumps(
            {"model": model_name, "input": cleaned},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/embed",
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self._open(request, timeout=25.0) as response:
                payload = self._decode_response(response)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(1000).decode("utf-8", errors="replace")
            except OSError:
                pass
            raise RuntimeError(
                f"Local Ollama embedding request failed (HTTP {exc.code}): {detail[:400]}"
            ) from exc
        except (OSError, urllib.error.URLError) as exc:
            raise RuntimeError("Local Ollama embedding request failed.") from exc

        raw_vectors = payload.get("embeddings")
        if not isinstance(raw_vectors, list) or len(raw_vectors) != len(cleaned):
            raise RuntimeError("Ollama returned the wrong number of embedding vectors.")
        vectors: list[list[float]] = []
        dimension = None
        for raw in raw_vectors:
            if not isinstance(raw, list) or not 2 <= len(raw) <= 8192:
                raise RuntimeError("Ollama returned an invalid embedding vector.")
            if dimension is None:
                dimension = len(raw)
            if len(raw) != dimension:
                raise RuntimeError("Ollama returned vectors with inconsistent dimensions.")
            if not all(type(value) in (int, float) and math.isfinite(value) for value in raw):
                raise RuntimeError("Ollama returned non-finite embedding values.")
            vectors.append([float(value) for value in raw])
        return vectors


class OllamaGoalEmbeddingReranker:
    """Rerank a bounded lexical candidate pool using cached local vectors."""

    def __init__(self, client: OllamaEmbeddingClient | None = None):
        self.client = client or OllamaEmbeddingClient()

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        if len(left) != len(right):
            raise ValueError("query and goal embedding dimensions do not match")
        dot = sum(a * b for a, b in zip(left, right))
        left_norm = math.sqrt(sum(value * value for value in left))
        right_norm = math.sqrt(sum(value * value for value in right))
        if left_norm <= 1e-12 or right_norm <= 1e-12:
            return 0.0
        return dot / (left_norm * right_norm)

    def rerank(self, query: str, goals: list, store, model_name: str) -> list:
        if not goals:
            return []
        cached: dict[str, list[float]] = {}
        missing = []
        for goal in goals:
            vector = store.cached_goal_embedding(goal, model_name)
            if vector is None:
                missing.append(goal)
            else:
                cached[goal.goal_id] = vector

        # Embed the query and all cache misses in a single bounded local call.
        inputs = [query] + [store._embedding_text(goal) for goal in missing]
        vectors = self.client.embed_many(model_name, inputs)
        if len(vectors) != len(inputs):
            raise RuntimeError("local embedding provider returned an incomplete batch")
        query_vector = vectors[0]
        for goal, vector in zip(missing, vectors[1:]):
            store.cache_goal_embedding(goal, model_name, vector)
            cached[goal.goal_id] = vector

        scored = []
        for index, goal in enumerate(goals):
            vector = cached.get(goal.goal_id)
            if vector is None:
                raise RuntimeError("a goal embedding was not available after local inference")
            score = self._cosine(query_vector, vector)
            scored.append((score, -index, goal))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored]
