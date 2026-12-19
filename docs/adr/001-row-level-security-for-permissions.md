# ADR 001: Enforce tenant and document permissions with PostgreSQL row-level security

**Status:** accepted

## Context
Most RAG systems filter by tenant in application code and filter document permissions after retrieval.
One missed `WHERE` clause, or a filter applied after the top-k cut, leaks data or silently drops results.

## Decision
Store clearance and group lists on every chunk and enforce them in RLS policies. Each transaction sets
`app.tenant_id`, `app.clearance`, `app.groups` and `app.is_admin`. The runtime role has no BYPASSRLS.
API key lookup uses one narrow SECURITY DEFINER function.

## Consequences
- A bug in application SQL cannot cross tenants or clearance levels.
- Vector search filters inside the query, so top-k contains only readable chunks.
- HNSW post-filtering can return fewer than k rows for very selective principals; mitigated with a
  larger `ef_search` and, for large tenants, partitioning or pgvector iterative scans.
