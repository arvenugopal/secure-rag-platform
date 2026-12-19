# Data protection notes (Singapore and Malaysia)

This is an engineering map of features to common obligations under Singapore's PDPA and Malaysia's
PDPA. It is not legal advice and does not by itself make a deployment compliant.

| Obligation theme | Platform feature |
| --- | --- |
| Purpose limitation and access | Clearance labels and group lists on every document; admin role has no content bypass |
| Protection | Encryption at rest (KMS) and in transit (TLS to ALB, Aurora `rds.force_ssl`, Redis TLS), RLS, private subnets, VPC endpoints for Bedrock |
| Retention and erasure | `DELETE /v1/documents/{id}` removes original, chunks and cached answers; S3 non-current versions expire after 30 days |
| Accuracy | Answers cite sources and refuse when support is weak |
| Accountability | Audit events for uploads, ingestion, queries (with cited documents), key changes and erasures |
| Data residency | Default region ap-southeast-1; tenants carry a `data_region`; model calls stay in region through Bedrock |
| Minimisation | Personal identifiers (NRIC/FIN, MyKad, phone, e-mail, card numbers) redacted before indexing |
