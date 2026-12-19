"""Model providers behind the gateway. All return the same `Completion` shape."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from ragplatform.storage.lexical import tokenize

# USD per 1M tokens (input, output). Reference prices; override per contract in config.
PRICES: dict[str, tuple[float, float]] = {
    "extractive-v1": (0.0, 0.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "anthropic.claude-haiku-4-5": (1.00, 5.00),
}


@dataclass(frozen=True)
class CompletionRequest:
    system: str
    prompt: str
    question: str
    sources: list[tuple[int, str, str]]  # (index, title, text)
    max_tokens: int


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class Provider(Protocol):
    name: str
    model: str

    def complete(self, request: CompletionRequest) -> Completion: ...


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


_SENT = re.compile(r"(?<=[.!?])\s+")


class ExtractiveProvider:
    """Offline, deterministic answerer: picks the source sentences that best match the question.

    It cannot hallucinate, which makes it a safe last fallback and a stable target for tests
    and the evaluation gate. Real deployments put an LLM provider in front of it.
    """

    name = "extractive"
    model = "extractive-v1"

    def __init__(self, max_sentences: int = 3) -> None:
        self.max_sentences = max_sentences

    def complete(self, request: CompletionRequest) -> Completion:
        terms = set(tokenize(request.question))
        min_overlap = 2 if len(terms) >= 3 else 1
        candidates: list[tuple[float, int, int, str]] = []
        for order, (idx, _title, text) in enumerate(request.sources):
            lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            sentences = [s for ln in lines for s in _SENT.split(ln)]
            for pos, raw in enumerate(sentences):
                sentence = " ".join(raw.split())
                if len(sentence) < 25 or sentence.count(" ") < 4:
                    continue  # headings and fragments
                overlap = len(terms & set(tokenize(sentence)))
                if overlap < min_overlap:
                    continue
                score = overlap / (len(terms) or 1) - 0.01 * order - 0.001 * pos
                candidates.append((score, idx, pos, sentence))
        candidates.sort(key=lambda c: c[0], reverse=True)
        if not candidates or candidates[0][0] < 0.3:
            text = "INSUFFICIENT_EVIDENCE"
        else:
            top = candidates[0][0]
            picked = [c for c in candidates[: self.max_sentences] if c[0] >= 0.6 * top]
            text = " ".join(f"{s.rstrip('.')}. [{idx}]" for _, idx, _, s in sorted(picked, key=lambda c: (c[1], c[2])))
        return Completion(text, self.model, estimate_tokens(request.prompt), estimate_tokens(text))


class OpenAICompatibleProvider:
    """Chat Completions API: OpenAI, Azure OpenAI, vLLM, LiteLLM proxy and others."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self.model = model
        self._client = httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)

    def complete(self, request: CompletionRequest) -> Completion:
        resp = self._client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "temperature": 0,
                "max_tokens": request.max_tokens,
                "messages": [
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.prompt},
                ],
            },
        )
        resp.raise_for_status()
        body = resp.json()
        usage = body.get("usage", {})
        text = body["choices"][0]["message"]["content"] or ""
        return Completion(
            text,
            self.model,
            int(usage.get("prompt_tokens", estimate_tokens(request.prompt))),
            int(usage.get("completion_tokens", estimate_tokens(text))),
        )


class BedrockConverseProvider:
    """Amazon Bedrock Converse API, called inside the tenant's AWS region."""

    name = "bedrock"

    def __init__(self, client: Any, model: str) -> None:
        self._client = client
        self.model = model

    def complete(self, request: CompletionRequest) -> Completion:
        resp = self._client.converse(
            modelId=self.model,
            system=[{"text": request.system}],
            messages=[{"role": "user", "content": [{"text": request.prompt}]}],
            inferenceConfig={"maxTokens": request.max_tokens, "temperature": 0},
        )
        text = "".join(part.get("text", "") for part in resp["output"]["message"]["content"])
        usage = resp.get("usage", {})
        return Completion(text, self.model, int(usage.get("inputTokens", 0)), int(usage.get("outputTokens", 0)))
