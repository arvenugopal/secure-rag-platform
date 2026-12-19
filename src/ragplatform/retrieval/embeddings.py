"""Embedding providers. `HashingEmbedder` is deterministic and offline, for tests and demos."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from typing import Any, Protocol

import httpx

from ragplatform.storage.lexical import tokenize


class Embedder(Protocol):
    model: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Feature-hashed unigrams and bigrams, L2 normalised. No model, no network."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.model = f"hashing-v1-{dim}"

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize(text)
        features = tokens + [f"{a}_{b}" for a, b in itertools.pairwise(tokens)]
        for feat in features:
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vec[idx] += sign * (1.0 if "_" not in feat else 0.5)
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class OpenAICompatibleEmbedder:
    """Any server that speaks the OpenAI embeddings API (OpenAI, Azure OpenAI, vLLM, Ollama)."""

    def __init__(self, base_url: str, api_key: str, model: str, dim: int, timeout: float = 20.0) -> None:
        self.model, self.dim = model, dim
        self._client = httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.post("/embeddings", json={"model": self.model, "input": texts, "dimensions": self.dim})
        resp.raise_for_status()
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        return [list(map(float, d["embedding"])) for d in data]


class BedrockTitanEmbedder:
    """Amazon Titan Text Embeddings V2 through Bedrock (data stays in the chosen AWS region)."""

    def __init__(self, client: Any, model: str = "amazon.titan-embed-text-v2:0", dim: int = 1024) -> None:
        self._client, self.model, self.dim = client, model, dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            body = json.dumps({"inputText": text, "dimensions": self.dim, "normalize": True})
            resp = self._client.invoke_model(modelId=self.model, body=body)
            out.append([float(v) for v in json.loads(resp["body"].read())["embedding"]])
        return out
