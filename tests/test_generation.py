from __future__ import annotations

import uuid

import pytest

from ragplatform.domain.errors import BudgetExceeded, ProviderUnavailable
from ragplatform.domain.models import TokenUsage
from ragplatform.generation.gateway import CircuitBreaker, ModelGateway, cost_usd
from ragplatform.generation.grounding import verify
from ragplatform.generation.providers import (
    BedrockConverseProvider,
    Completion,
    CompletionRequest,
    ExtractiveProvider,
    OpenAICompatibleProvider,
)
from ragplatform.retrieval.hybrid import reciprocal_rank_fusion
from ragplatform.storage.memory import MemoryRepository

REQ = CompletionRequest("sys", "prompt text", "q", [(1, "t", "Body text here for the source.")], 50)


class Failing:
    name, model = "flaky", "m"

    def __init__(self):
        self.calls = 0

    def complete(self, request):
        self.calls += 1
        raise TimeoutError("upstream timeout")


class Fixed:
    name, model = "fixed", "gpt-4.1-mini"

    def complete(self, request):
        return Completion("Answer. [1]", self.model, 1000, 500)


def test_gateway_falls_back_and_meters_cost():
    repo = MemoryRepository()
    tenant = uuid.uuid4()
    gw = ModelGateway([Failing(), Fixed()], repo, monthly_token_budget=10_000)
    result = gw.complete(tenant, REQ)
    assert result.provider == "fixed" and result.fallbacks == 1
    assert result.usage == TokenUsage(1000, 500, cost_usd("gpt-4.1-mini", 1000, 500))
    assert repo.month_tokens(tenant) == 1500


def test_breaker_opens_and_skips_failing_provider():
    clock = [0.0]
    flaky = Failing()
    gw = ModelGateway(
        [flaky, Fixed()], MemoryRepository(), 10**9, breaker_threshold=2, breaker_cooldown=30, clock=lambda: clock[0]
    )
    for _ in range(4):
        gw.complete(uuid.uuid4(), REQ)
    assert flaky.calls == 2  # breaker opened after two failures
    clock[0] = 31
    gw.complete(uuid.uuid4(), REQ)
    assert flaky.calls == 3  # half-open retry after cooldown


def test_breaker_resets_on_success():
    b = CircuitBreaker(1, 10, clock=lambda: 0.0)
    b.failure()
    assert not b.available()
    b.success()
    assert b.available()


def test_budget_and_total_outage():
    repo = MemoryRepository()
    tenant = uuid.uuid4()
    repo.add_usage(tenant, "m", TokenUsage(600, 500))
    with pytest.raises(BudgetExceeded):
        ModelGateway([Fixed()], repo, monthly_token_budget=1000).complete(tenant, REQ)
    with pytest.raises(ProviderUnavailable):
        ModelGateway([Failing()], MemoryRepository(), 10**6).complete(uuid.uuid4(), REQ)


def test_grounding_keeps_supported_and_drops_invented_sentences():
    sources = {1: "Customers may dispute a card charge within 60 calendar days of the statement date."}
    good = "Customers may dispute a card charge within 60 calendar days. [1]"
    report = verify(good + " The bank also pays customers a bonus of SGD 500 for every dispute. [1]", sources, 0.5)
    assert report.text == good and report.supported == 1 and report.total == 2 and report.grounded


def test_grounding_rejects_uncited_and_bad_citations():
    sources = {1: "Branches open at 9.30 am."}
    assert not verify("Branches open at 9.30 am.", sources, 0.5).grounded
    assert not verify("Branches open at 9.30 am. [7]", sources, 0.5).grounded


def test_extractive_provider_cites_and_refuses():
    sources = [(1, "a", "Customers may raise a card dispute within 60 calendar days of the statement date.")]
    ok = ExtractiveProvider().complete(CompletionRequest("", "", "How many days to raise a card dispute?", sources, 50))
    assert ok.text.endswith("[1]") and "60" in ok.text
    no = ExtractiveProvider().complete(CompletionRequest("", "", "Weather in Kuala Lumpur tomorrow?", sources, 50))
    assert no.text == "INSUFFICIENT_EVIDENCE"


def test_rrf_rewards_agreement():
    from ragplatform.domain.models import Chunk, Classification

    def mk(i):
        return Chunk(
            uuid.UUID(int=i),
            uuid.UUID(int=0),
            uuid.UUID(int=0),
            "t",
            i,
            None,
            "x",
            (),
            Classification.PUBLIC,
            frozenset(),
        )

    a, b, c = mk(1), mk(2), mk(3)
    fused = reciprocal_rank_fusion([(a, 0.9), (b, 0.8)], [(b, 5.0), (c, 4.0)])
    assert fused[0].chunk.id == b.id and fused[0].dense_score == 0.8 and fused[0].lexical_score == 5.0


def test_openai_compatible_provider_request_shape(monkeypatch):
    import httpx

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Hi. [1]"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            },
        )

    p = OpenAICompatibleProvider("https://llm.example/v1", "secret", "gpt-4.1-mini", 5)
    p._client = httpx.Client(
        base_url="https://llm.example/v1",
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer secret"},
    )
    out = p.complete(REQ)
    assert out.text == "Hi. [1]" and out.input_tokens == 12 and seen["auth"] == "Bearer secret"
    assert b'"temperature":0' in seen["body"].replace(b" ", b"")


def test_bedrock_converse_provider_parses_response():
    class FakeBedrock:
        def converse(self, **kwargs):
            assert kwargs["inferenceConfig"]["temperature"] == 0
            return {
                "output": {"message": {"content": [{"text": "Yes. [1]"}]}},
                "usage": {"inputTokens": 40, "outputTokens": 4},
            }

    out = BedrockConverseProvider(FakeBedrock(), "anthropic.claude-haiku-4-5").complete(REQ)
    assert out == Completion("Yes. [1]", "anthropic.claude-haiku-4-5", 40, 4)
