# ADR 003: A model gateway with budgets, breakers and an offline last resort

**Status:** accepted

## Context
Model providers throttle and fail. Tenants need cost control. Tests and CI must not depend on keys.

## Decision
All generation goes through `ModelGateway`: ordered provider chain (for example Bedrock, then an
OpenAI-compatible endpoint), a circuit breaker per provider, a monthly token budget per tenant checked
before each call, and cost metering per model. The final provider is an extractive answerer that only
quotes retrieved sentences, so it cannot invent facts.

## Consequences
- Degraded mode returns quoted, cited answers instead of errors.
- The evaluation gate runs offline and deterministically in CI.
- Prices in `providers.PRICES` are reference values and must be kept current per contract.
