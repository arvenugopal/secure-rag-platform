# ADR 002: Hybrid retrieval fused with Reciprocal Rank Fusion

**Status:** accepted

## Context
Policy questions mix exact terms (product codes, thresholds, form names) with paraphrase. Dense search
misses exact tokens; keyword search misses paraphrase.

## Decision
Run pgvector cosine search and PostgreSQL full-text search (OR query of sanitised terms) in parallel
candidate pools and fuse ranks with RRF (k = 60). Apply a relevance gate before generation.

## Consequences
- No score normalisation between incompatible scales.
- Both indexes live in PostgreSQL, so no second search cluster to secure and run.
- A cross-encoder reranker can be added after fusion behind the same interface.
