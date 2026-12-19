"""Model gateway: ordered fallback, circuit breakers, per-tenant token budgets and cost metering."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from ragplatform.domain.errors import BudgetExceeded, ProviderUnavailable
from ragplatform.domain.models import TokenUsage
from ragplatform.generation.providers import PRICES, Completion, CompletionRequest, Provider
from ragplatform.storage.ports import Repository

log = logging.getLogger(__name__)


class CircuitBreaker:
    def __init__(self, threshold: int, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold = threshold
        self.cooldown = cooldown
        self._clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        if self.opened_at is None:
            return True
        return self._clock() - self.opened_at >= self.cooldown  # half-open: allow one try

    def success(self) -> None:
        with self._lock:
            self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = self._clock()


@dataclass(frozen=True)
class GatewayResult:
    completion: Completion
    provider: str
    usage: TokenUsage
    fallbacks: int


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return round((input_tokens * price_in + output_tokens * price_out) / 1_000_000, 6)


class ModelGateway:
    def __init__(
        self,
        providers: list[Provider],
        repo: Repository,
        monthly_token_budget: int,
        breaker_threshold: int = 3,
        breaker_cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not providers:
            raise ValueError("at least one provider is required")
        self.providers = providers
        self.repo = repo
        self.budget = monthly_token_budget
        self.breakers = {p.name: CircuitBreaker(breaker_threshold, breaker_cooldown, clock) for p in providers}

    def complete(self, tenant_id: uuid.UUID, request: CompletionRequest) -> GatewayResult:
        used = self.repo.month_tokens(tenant_id)
        if used >= self.budget:
            raise BudgetExceeded("the tenant's monthly token budget is used up")
        fallbacks = 0
        for provider in self.providers:
            breaker = self.breakers[provider.name]
            if not breaker.available():
                fallbacks += 1
                continue
            try:
                completion = provider.complete(request)
            except Exception as exc:  # any provider failure moves to the next one
                breaker.failure()
                fallbacks += 1
                log.warning("provider failed", extra={"provider": provider.name, "error": type(exc).__name__})
                continue
            breaker.success()
            usage = TokenUsage(
                completion.input_tokens,
                completion.output_tokens,
                cost_usd(completion.model, completion.input_tokens, completion.output_tokens),
            )
            self.repo.add_usage(tenant_id, completion.model, usage)
            return GatewayResult(completion, provider.name, usage, fallbacks)
        raise ProviderUnavailable("no model provider is available")
