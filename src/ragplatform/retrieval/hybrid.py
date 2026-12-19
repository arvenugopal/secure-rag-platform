"""Hybrid retrieval: dense and full-text candidates fused with Reciprocal Rank Fusion."""

from __future__ import annotations

import uuid

from ragplatform.domain.models import Chunk, Principal, ScoredChunk
from ragplatform.retrieval.embeddings import Embedder
from ragplatform.storage.ports import Repository

RRF_K = 60


def reciprocal_rank_fusion(
    dense: list[tuple[Chunk, float]], lexical: list[tuple[Chunk, float]], k: int = RRF_K
) -> list[ScoredChunk]:
    fused: dict[uuid.UUID, float] = {}
    by_id: dict[uuid.UUID, Chunk] = {}
    dense_scores = {c.id: s for c, s in dense}
    lexical_scores = {c.id: s for c, s in lexical}
    for ranking in (dense, lexical):
        for rank, (chunk, _) in enumerate(ranking):
            by_id[chunk.id] = chunk
            fused[chunk.id] = fused.get(chunk.id, 0.0) + 1.0 / (k + rank + 1)
    ordered = sorted(fused.items(), key=lambda x: x[1], reverse=True)
    return [ScoredChunk(by_id[cid], score, dense_scores.get(cid), lexical_scores.get(cid)) for cid, score in ordered]


class HybridRetriever:
    def __init__(self, repo: Repository, embedder: Embedder, candidate_pool: int, min_relevance: float) -> None:
        self.repo = repo
        self.embedder = embedder
        self.pool = candidate_pool
        self.min_relevance = min_relevance

    def retrieve(self, principal: Principal, question: str, top_k: int) -> list[ScoredChunk]:
        vector = self.embedder.embed([question])[0]
        dense = self.repo.dense_search(principal, vector, self.pool)
        lexical = self.repo.lexical_search(principal, question, self.pool)
        fused = reciprocal_rank_fusion(dense, lexical)
        # Relevance gate: a chunk must match lexically or be clearly close in vector space.
        relevant = [s for s in fused if (s.lexical_score or 0) > 0 or (s.dense_score or 0) >= self.min_relevance * 3]
        return relevant[:top_k]


def pack_context(chunks: list[ScoredChunk], token_budget: int) -> list[ScoredChunk]:
    """Keep the best chunks that fit the budget (about 4 characters per token)."""
    packed, used = [], 0
    for s in chunks:
        cost = len(s.chunk.text) // 4 + 8
        if used + cost > token_budget:
            continue
        packed.append(s)
        used += cost
    return packed
