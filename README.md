# Secure RAG Platform

## Description

A multi-tenant, permission-aware retrieval augmented generation (RAG) platform for enterprise documents.
Employees and internal services ask questions in plain language and get short answers that cite the
exact documents they came from, drawn only from documents each person is cleared to read. Every model
call goes through a governed gateway with fallbacks, budgets and cost metering, and every answer is
checked against its sources before anyone sees it.

This is a production-grade reference build: it is designed, tested and packaged the way a production
service would be, with AWS infrastructure as code for Singapore (ap-southeast-1). It has not been
deployed, and nothing here claims to run in production.

## Objective

Show how to put generative AI over sensitive enterprise knowledge without the usual failure modes:

- **No data crossing boundaries.** Tenant isolation and document-level clearance are enforced inside
  PostgreSQL with row-level security, not only in application code.
- **No confident wrong answers.** Answers must cite sources that support them, or the platform refuses.
- **No surprise bills or outages.** A model gateway applies per-tenant token budgets, circuit breakers
  and provider fallback.
- **Evidence for auditors.** Every upload, answer, refusal, key change and erasure is audited, and a
  release-blocking evaluation gate proves zero permission leaks on every commit.

## Use cases

| Scenario | Who uses it | What they ask | Platform features it relies on |
| --- | --- | --- | --- |
| **Banking policy and procedures assistant** (the demo data) | Branch tellers, card operations, compliance analysts, executives | "How long does a customer have to dispute a card charge?" | Clearance labels (a teller never sees AML runbooks), group lists (compliance-only content), NRIC/MyKad redaction, audit trail for regulators, citation-or-refuse |
| **Telco network operations runbooks** | NOC engineers, field teams, vendor contractors | "What is the rollback step for a failed core router upgrade?" | Groups per vendor so contractors see only their equipment, PDF runbooks with page citations, SSE streaming during incidents, model fallback when one provider is throttled |
| **Insurance claims handling** | Claims officers, underwriters, fraud team | "Is water damage from a burst pipe covered under the home plan?" | Policy wordings cited by page, restricted fraud-investigation notes, personal data redaction in claim files, right-to-erasure for closed claims |
| **IT and HR helpdesk** | Every employee, service desk agents, HR business partners | "How do I request VPN access?" / "What is the parental leave policy in Malaysia?" | OIDC sign-in with groups from the identity provider, public vs internal labels, answer cache scoped by access level, usage and cost per department |
| **Multi-client knowledge base for a SaaS or consulting firm** | Account teams and client users | "What did we agree on data retention for this client?" | Hard tenant isolation per client in RLS, per-tenant data region and token budget, client-scoped API keys for integrations |
| **Public sector or regulated research library** | Policy officers, analysts | "Which circular changed the reporting threshold?" | Restricted labels for draft papers, in-region model calls through Bedrock VPC endpoints, evaluation gate before each release |

## What makes it different

| Capability | How it works |
| --- | --- |
| Permission-aware retrieval | Each chunk carries a clearance label and group list. RLS policies filter vector and full-text search inside the query, so top-k never contains forbidden rows. Admins can manage document metadata but get no content bypass. |
| Hybrid search | pgvector HNSW cosine search plus PostgreSQL full-text search, fused with Reciprocal Rank Fusion, then a relevance gate. |
| Model gateway | Ordered providers (Amazon Bedrock, any OpenAI-compatible endpoint, offline extractive answerer), circuit breakers, per-tenant monthly token budgets, per-model cost metering. |
| Guardrails | Injection screening of questions and of every ingested chunk (suspicious chunks are quarantined and never reach a model); redaction of Singapore NRIC/FIN (checksum verified), Malaysian MyKad, phones, e-mail and card numbers; citation verifier that removes unsupported sentences or refuses. |
| Safe caching | Cache keys include the tenant's content epoch and the caller's access fingerprint, so an answer built from restricted sources is never served to someone with less access, and any upload or erasure invalidates old answers. |
| Governance | Audit events, usage endpoint, right-to-erasure endpoint, one-time API keys stored only as HMAC hashes, OIDC tokens validated against JWKS. |
| Evaluation gate | 15 golden cases over a fictional bank's documents measure retrieval recall, citation precision, answer accuracy, refusal accuracy, permission leaks and personal data in answers. CI fails on any leak. |

## Architecture

```mermaid
flowchart LR
  Client[Browser or service] --> WAF[WAF + ALB]
  WAF --> API[FastAPI on ECS Fargate]
  API --> PG[(Aurora PostgreSQL<br/>pgvector + RLS)]
  API --> Redis[(ElastiCache)]
  API --> S3[(S3, SSE-KMS)]
  API --> GW{{Model gateway}}
  GW --> Bedrock[Amazon Bedrock]
  GW --> OAI[OpenAI-compatible]
  GW --> EX[Extractive fallback]
  Worker[Ingestion worker] --> Redis
  Worker --> PG
  Worker --> S3
```

Details: [architecture](docs/ARCHITECTURE.md), [security model and OWASP LLM Top 10 mapping](docs/SECURITY.md),
[operations and SLOs](docs/OPERATIONS.md), [Singapore and Malaysia data protection notes](docs/DATA-PROTECTION.md),
and the [decision records](docs/adr/).

## Quick start

Requirements: Python 3.12+. Docker is optional.

```bash
pip install -e ".[dev]"
ragctl demo            # in-memory API with the demo bank documents and four sample keys
```

Open the printed workspace URL, paste the teller key and ask "What is the cash deposit threshold for AML
review?". The teller gets a refusal. Paste the compliance analyst key and ask "Who must review a cash
deposit of SGD 20,000 or more?" and the answer arrives with its citation.

From the command line:

```bash
curl -s -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"question": "How many days does a customer have to raise a card dispute?"}' \
  http://127.0.0.1:8000/v1/query

curl -N -H "X-API-Key: $KEY" -H "Accept: text/event-stream" -H "Content-Type: application/json" \
  -d '{"question": "When is provisional credit posted?"}' http://127.0.0.1:8000/v1/query
```

Full local stack with PostgreSQL, Redis and a separate worker:

```bash
docker compose up --build
docker compose exec api ragctl create-tenant "Example Bank"
```

## API

| Method and path | Role | Purpose |
| --- | --- | --- |
| `POST /v1/documents` | editor | Upload `.txt`, `.md` or `.pdf` with `classification` and `allowed_groups` (202, ingested by the worker) |
| `GET /v1/documents`, `GET /v1/documents/{id}` | reader | Documents the caller may see |
| `DELETE /v1/documents/{id}` | editor (own) or admin | Right-to-erasure: original, chunks and cached answers |
| `POST /v1/query` | reader | JSON answer, or SSE events `retrieval`, `answer`, `done` |
| `GET /v1/admin/audit`, `GET /v1/admin/usage` | admin | Audit trail, token use and cost by model |
| `POST/GET/DELETE /v1/admin/api-keys` | admin | Issue (shown once), list, revoke keys; never above the admin's own clearance |
| `GET /healthz`, `/readyz`, `/metrics` | none / token | Liveness, readiness, Prometheus metrics (bearer token) |

OpenAPI docs are served at `/docs`.

## Configuration

All settings use the `RAG_` prefix (see `src/ragplatform/config.py` and `.env.example`). The main ones:

| Variable | Default | Purpose |
| --- | --- | --- |
| `RAG_REPOSITORY_BACKEND` | `memory` | `postgres` for real deployments |
| `RAG_QUEUE_BACKEND` | `inline` | `redis` to ingest in the separate worker |
| `RAG_BLOB_BACKEND` | `memory` | `local` or `s3` |
| `RAG_GENERATION_PROVIDERS` | `extractive` | Ordered fallback chain, for example `bedrock,extractive` |
| `RAG_EMBEDDING_PROVIDER` | `hashing` | `bedrock` (Titan v2, 1024 dimensions) or `openai` |
| `RAG_TENANT_MONTHLY_TOKEN_BUDGET` | `2000000` | Hard monthly cap per tenant |
| `RAG_OIDC_ISSUER`, `RAG_OIDC_AUDIENCE`, `RAG_OIDC_JWKS_URL` | unset | Enable sign-in with your identity provider |
| `RAG_PII_POLICY` | `redact` | `redact` or `flag` personal data at ingestion |

Staging and production refuse to start with the development pepper or in-memory storage.

## Quality gates

| Check | Local | CI |
| --- | --- | --- |
| Lint and format | `make lint` (ruff) | yes |
| Strict typing | `make typecheck` (mypy strict) | yes |
| Unit, API and red-team tests, coverage at least 80% | `make test` | yes |
| PostgreSQL RLS and Redis integration tests, migrations idempotent | `make integration` with `RAG_TEST_DATABASE_URL`, `RAG_TEST_REDIS_URL` | yes, service containers |
| Evaluation gate | `make eval` | yes, report uploaded as an artifact |
| Container build, non-root user, health check | `docker build .` | yes |
| Terraform fmt, validate, Checkov | `terraform validate`, `checkov -d infra/terraform/aws` | yes |

Latest local run: 88 tests passed (including integration tests against PostgreSQL 16 with pgvector and
Redis), coverage 88%, evaluation gate 15 of 15 cases with 0 permission leaks and 0 personal data in answers,
Checkov 301 passed and 0 failed (14 skipped, each with a reason in the code).

## Infrastructure (AWS, ap-southeast-1)

`infra/terraform/aws` provisions a VPC across three zones with VPC endpoints for Bedrock, Secrets
Manager, KMS, ECR and logs; Aurora PostgreSQL 16 Serverless v2 (encrypted, IAM auth, forced TLS,
Performance Insights); ElastiCache with TLS and auth; private S3 with SSE-KMS, versioning and expiry
of old versions; ECS Fargate (ARM64) API and worker with read-only, non-root containers; an HTTPS ALB
with WAF managed rules and a per-IP rate rule; access logs, flow logs and alarms. `envs/staging.tfvars`
and `envs/prod.tfvars` size it per environment.

## Repository layout

```
src/ragplatform/
  api/            FastAPI app, schemas, ASGI entry point
  domain/         Types and errors
  security/       Access rules, auth (API keys, OIDC), PII, injection scanner
  ingestion/      Parsers, chunker, ingestion service
  retrieval/      Embedders, hybrid retrieval and context packing
  generation/     Providers, model gateway, prompts, citation verifier
  storage/        Ports, in-memory, PostgreSQL and Redis adapters, blob stores
  eval/           Offline evaluation harness
  web/            Workspace (static, text-only rendering)
migrations/       Schema and RLS policies
eval/             Demo corpus (fictional bank), golden questions, thresholds
infra/terraform/  AWS infrastructure
tests/            Unit, API, red-team, eval and integration tests
docs/             Architecture, security, operations, data protection, ADRs
```

## Credits

Inspired by the scope of Emmanuel Massawe's
[Enterprises-Rag-Platform](https://github.com/emmanuelmassawe/Enterprises-Rag-Platform)
(multi-tenant RAG gateway with tenant row-level security). This repository is an independent design and
implementation; no code, text or files were copied from it.

## Author

Venugopal A.R., Chief Cloud Architect (AI Automation). Licensed under the MIT License.
