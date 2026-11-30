# 42 · Controlled Quick search comparison

## Problem

A local A/B stripped query strings from ingestion URLs. This collapsed job IDs in employer links such as `?gh_jid=`. Its alternate Quick adapter also bypassed production prefiltering and used a private result cap. Agent, search and recording differences made the resulting timings and quality hard to attribute.

## Contract

- Import frozen ATS rows keyed by vendor posting identity with the production URL normalizer as the fallback. Record input and retained counts by board and fail on unexpected collisions between source IDs.
- Compare deterministic search quality on an immutable corpus with labels separate from the retrieval input. Exercise the real gather path at the source adapter boundary and preserve filtering, ranking and output limits.
- For an agent comparison, predeclare corpus checksums, model, order, access to full text, stopping rule, tool limits and output size. Report latency, model usage and cache token classes separately from acquisition, with sample-size and deduplication sensitivity.
- Keep live capture and deterministic replay separate. New agent/provider runs require fresh snapshots and their own telemetry. Production quality changes must also pass the existing labelled benchmark.

## Acceptance

Distinct Greenhouse employer links differing by posting ID survive ingestion. Tracking-only variants of one job collapse. A repeatable offline replay reports relevant counts by stage without network requests or access to the user's real state.
