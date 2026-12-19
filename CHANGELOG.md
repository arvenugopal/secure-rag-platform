# Changelog

## 0.1.0 (2026-12-19)

First reference build.

- Multi-tenant API (FastAPI) with hashed API keys and OIDC bearer tokens.
- Permission-aware retrieval: tenant isolation plus document clearance and group lists, enforced in
  PostgreSQL row-level security and mirrored in the application layer.
- Hybrid retrieval (pgvector HNSW + PostgreSQL full text) fused with Reciprocal Rank Fusion.
- Model gateway with ordered fallback, circuit breakers, per-tenant monthly token budgets and cost metering
  (Amazon Bedrock, OpenAI-compatible endpoints, offline extractive provider).
- Guardrails: prompt-injection screening of questions and every ingested chunk, chunk quarantine,
  Singapore/Malaysia personal data redaction, citation verification that withholds unsupported answers.
- Right-to-erasure endpoint, audit trail, usage reporting, Server-Sent Events streaming, web workspace.
- Offline evaluation gate in CI (recall, citation precision, accuracy, refusals, zero permission leaks).
- AWS Terraform for ap-southeast-1: ECS Fargate, Aurora PostgreSQL Serverless v2, ElastiCache, S3 with KMS,
  ALB with WAF, VPC endpoints, alarms.
