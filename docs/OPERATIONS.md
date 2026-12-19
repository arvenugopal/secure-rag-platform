# Operations

## Service levels (proposed)

| Indicator | Objective |
| --- | --- |
| API availability (non-5xx) | 99.9% monthly |
| p95 latency, non-model endpoints | 300 ms |
| p95 time to full answer | 8 s (alarm in Terraform) |
| Ingestion to ready, 20-page PDF | 2 minutes |
| Permission leaks in the evaluation gate | 0, release blocking |

## Deploy (AWS)

1. Bootstrap remote state, then `terraform init -backend-config=...` in `infra/terraform/aws`.
2. `terraform apply -var-file=envs/staging.tfvars` with a real certificate ARN and image tag.
3. Run the migration task with the RDS-managed owner secret:
   `ragctl migrate --dir migrations --create-login-role rag_app_login`, then write the runtime
   connection string (`rag_app_login`, TLS required) to the `runtime-db-url` secret.
4. Push the image tagged with the git SHA to ECR and roll the services.
5. `ragctl create-tenant "<name>" --region ap-southeast-1` and hand the one-time admin key over
   through a secrets manager, never e-mail.

Nothing in this repository has been deployed; these steps describe the intended path.

## Runbook

| Symptom | First checks |
| --- | --- |
| Many refusals after a release | Run `make eval`; compare retrieval recall and grounding; check `min_relevance` |
| `model_fallbacks` in guardrail flags | Bedrock throttling or outage; breaker opens after 3 failures for 30 s |
| `token_budget_exceeded` (429) | Tenant hit its monthly budget; review usage at `/v1/admin/usage` |
| Documents stuck in `queued` | Worker health, queue depth, `rag:ingest:inflight` list after a crash |
| Rate limit errors spike | Redis reachability; the stricter local fallback is active while Redis is down |
| Quarantined chunks reported | Review the document with the uploader; a vendor file with hidden instructions is a security event |

## Key rotation

- API keys: issue a new key, switch the client, revoke the old key (`DELETE /v1/admin/api-keys/{id}`).
- Pepper: rotating it invalidates every key. Plan a re-issue window per tenant.
