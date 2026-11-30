# 40 · Quick search recall and ranking

## Problem

The Quick ATS pass dropped listings that offered both an EMEA home-based option and an overseas office. The lexical ranker favored generic title overlap over production responsibilities. A three-per-employer cap removed suitable roles before eligibility review.

## Contract

- Recognize geographically scoped home-based ATS alternatives independently of optional office locations. Preserve hard office-only and profile exclusion rules, and leave eligibility verification to the judgment stage.
- Rank using phrase-level profile signals, direct role responsibilities and scoped geography. An explicit query adds a ranking signal while preserving the original profile context.
- Reserve employer diversity decisions for the presentation of judged candidates. Before judgment, retain distinct openings in score order within the overall response limit. Continue removing repeated posting identities and repeated employer/title/locale combinations.
- Expose board prefilter and candidate-limit counts in discovery diagnostics.

## Acceptance

Replay mixed Canonical-style ATS locations and the office-only control. Verify that role evidence outranks boilerplate and that an eligible fourth opening from an employer survives into the discovery batch. Pass the labelled benchmark and the parity suite.
