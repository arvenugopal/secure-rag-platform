# Architecture

## Context

```mermaid
flowchart LR
  User[Employee in browser] -->|OIDC token| API
  Service[Internal service] -->|API key| API
  subgraph AWS ap-southeast-1
    WAF[WAF + ALB] --> API[API tasks<br/>FastAPI on ECS Fargate]
    API --> PG[(Aurora PostgreSQL<br/>pgvector + RLS)]
    API --> Redis[(ElastiCache<br/>limits, cache epochs, queue)]
    API --> S3[(S3 originals<br/>SSE-KMS)]
    API --> Bedrock[Amazon Bedrock<br/>via VPC endpoint]
    Worker[Ingestion worker] --> Redis
    Worker --> S3
    Worker --> PG
    Worker --> Bedrock
  end
  IdP[Identity provider] -. JWKS .-> API
```

## Layers

The code follows ports and adapters. The core never imports a database driver or web framework.

| Layer | Package | Responsibility |
| --- | --- | --- |
| Transport | `api/` | HTTP, SSE, auth headers, problem responses, security headers |
| Application | `query.py`, `ingestion/pipeline.py` | Orchestration of guardrails, retrieval, generation and audit |
| Domain | `domain/`, `security/` | Pure types, access rules, PII and injection detection |
| Ports | `storage/ports.py` | Repository, blob, queue, limiter and cache interfaces |
| Adapters | `storage/memory.py`, `postgres.py`, `redis_backends.py`, `blobs.py` | Real and in-memory implementations |
| Composition | `container.py` | Builds everything from settings in one place |

## Query path

```mermaid
sequenceDiagram
  actor U as User
  participant A as API
  participant G as Guardrails
  participant C as Answer cache
  participant R as Retriever
  participant DB as PostgreSQL (RLS)
  participant M as Model gateway
  participant V as Citation verifier
  U->>A: POST /v1/query
  A->>G: injection scan, PII redaction of question
  A->>C: key = tenant + epoch + access fingerprint + question
  C-->>A: miss
  A->>R: hybrid retrieve(principal)
  R->>DB: vector search + full-text search (session sets tenant, clearance, groups)
  DB-->>R: only rows the principal may read, quarantined chunks excluded
  R-->>A: RRF-fused, relevance-gated, packed to token budget
  A->>M: fenced sources + question (fallback chain, budget, breaker)
  M-->>A: answer with [n] citations
  A->>V: every sentence must cite a source that supports it
  V-->>A: grounded text, or refusal
  A->>A: redact PII in output, audit, cache
  A-->>U: JSON or SSE (retrieval, answer, done)
```

## Ingestion path

1. `POST /v1/documents` checks the editor role and that the label is not above the uploader's clearance,
   sniffs the real file type from its bytes, deduplicates by SHA-256 per tenant, stores the original
   and enqueues a job. It returns 202.
2. The worker parses (text, Markdown, PDF with page numbers), chunks by headings and paragraphs, redacts
   personal data, scans every chunk for injected instructions (suspicious chunks are stored but
   quarantined), embeds in batches and writes chunks with the document's label and group list.
3. Transient failures retry up to three times; bad input fails fast. Finishing bumps the tenant's cache
   epoch so no stale answer survives.

## Access model

- **Tenant**: hard boundary, enforced by RLS on every table.
- **Clearance**: public < internal < confidential < restricted. A principal reads a chunk only when
  its clearance is at least the chunk's label.
- **Groups**: when a document lists groups, the principal must share at least one.
- **Roles**: reader (ask), editor (upload, erase own), admin (keys, audit, usage, metadata of all
  documents). Admin gives no content bypass: managing documents is not the same as being cleared to read them.

The same rule exists in `security/access.py` and in the SQL policies in `migrations/001_init.sql`.
The evaluation suite runs against both backends to show they agree.

## Scaling notes

- API tasks are stateless; scale on CPU. Answer latency is dominated by the model call.
- HNSW with RLS post-filters rows. For large tenants raise `hnsw.ef_search` (set per transaction) or
  use pgvector 0.8 iterative scans; partition `chunks` by tenant for the largest customers.
- The worker scales independently on queue depth.
