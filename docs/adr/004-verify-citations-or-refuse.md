# ADR 004: Verify citations, refuse when support is weak

**Status:** accepted

## Context
Instructions alone do not stop a model from adding unsupported sentences, and a confident wrong answer
about a policy is worse than no answer.

## Decision
After generation, split the answer into sentences. Keep a sentence only if it cites a valid source and
at least half of its content words appear in that source. If fewer than half the sentences survive,
return a refusal with a reason code. Redact personal data in what remains.

## Consequences
- Users see either grounded text with citations or a clear refusal.
- Lexical support is a cheap proxy for entailment; an LLM judge can replace it for higher-risk tenants.
