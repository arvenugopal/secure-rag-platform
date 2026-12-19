# Security model

## Threats and controls

| Threat | Control | Where |
| --- | --- | --- |
| Another tenant's data in an answer | RLS on every table, session context per transaction, app role without BYPASSRLS | `migrations/001_init.sql`, `storage/postgres.py` |
| Employee sees a document above their clearance | Clearance and group checks in RLS and in code; cache key includes the access fingerprint | `security/access.py`, `query.py` |
| Stolen API key in the database | Only an HMAC-SHA256 (with a server-side pepper) is stored; constant-time compare | `security/auth.py` |
| Forged or expired OIDC token | Signature via JWKS, issuer, audience, expiry and required claims checked | `security/auth.py` |
| Prompt injection in the question | Heuristic scan blocks and audits | `security/injection.py` |
| Indirect injection in a document | Every chunk scanned at ingestion; suspicious chunks quarantined and never sent to a model; sources fenced as data in the prompt | `ingestion/pipeline.py`, `generation/prompts.py` |
| Hallucinated or unsupported answer | Citation verifier keeps only sentences whose words appear in a cited source; otherwise refuses | `generation/grounding.py` |
| Personal data leaking into answers or logs | Redaction at ingestion, on questions and on answers; logs hold no bodies | `security/pii.py`, `observability.py` |
| Cost runaway or model outage | Per-tenant monthly token budget, circuit breakers, ordered fallback | `generation/gateway.py` |
| Abuse and scraping | Per-principal token bucket (Redis, with stricter local fallback), WAF rate rule | `storage/redis_backends.py`, Terraform |
| Malicious upload | Type sniffed from bytes, size and page limits, encrypted PDFs refused, UTF-8 only | `ingestion/parsers.py` |
| Data kept after a deletion request | Erasure removes original, rows and chunks, bumps cache epoch; S3 old versions expire after 30 days | `ingestion/pipeline.py`, Terraform |

## OWASP Top 10 for LLM applications (2025) mapping

| Risk | Coverage |
| --- | --- |
| LLM01 Prompt injection | Input scan, chunk quarantine, fenced sources, verifier |
| LLM02 Sensitive information disclosure | RLS, clearance, PII redaction, scoped cache |
| LLM03 Supply chain | Pinned GitHub Actions SHAs, immutable ECR tags with scan on push |
| LLM04 Data and model poisoning | Ingestion scan and quarantine, audit of every upload |
| LLM05 Improper output handling | Answers are plain text; the web client inserts text only, never HTML |
| LLM06 Excessive agency | The model has no tools; it can only write text that is then verified |
| LLM07 System prompt leakage | Probing questions blocked; the prompt holds no secrets |
| LLM08 Vector and embedding weaknesses | Access control applied inside the vector query, per tenant and label |
| LLM09 Misinformation | Citation verification and refusal when support is weak |
| LLM10 Unbounded consumption | Token budgets, rate limits, question length and upload limits |

## Known limits

- The injection scanner is a heuristic. It is one layer, not the defence.
- The verifier checks lexical support, not entailment. A model-based judge can be added behind the
  same interface for higher-risk use.
- Group names come from the identity provider. Keep group claims short and controlled.
