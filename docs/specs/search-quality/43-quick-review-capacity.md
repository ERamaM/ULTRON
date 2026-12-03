# 43 · Fair review capacity in Quick Search

## Evidence and objective

The 3 December 2026 Senior AI comparison returned 60 dossiers. Fifteen came from one employer for variants of the same AI Data role. Six strong matches were visible in the first batch. One targeted follow-up raised the result to nine strong matches and two published salary bands. The independent search found ten strong matches and three published salary bands. These counts establish a problem for that run. They do not establish which retrieval stages caused every miss.

Use the saved Senior AI, mid-level full-stack/data, LATAM backend, EU finance/FP&A, and Spain/EU materials development profiles. Keep user-specific data and raw captures in private, isolated experiment state.

## Hypotheses

1. **Defer employer overflow at presentation.** Prefer up to three dossiers per normalized employer before showing extra dossiers. Preserve the existing read-status and location-priority tiers, and fill unused positions from the deferred candidates. This should improve the number of distinct employer opportunities visible at a fixed review limit with no extra network requests. Start here because the loss of review positions is directly observed.
2. **Collapse cross-market copies by inferred requisition family.** This could free more positions but introduces an identity risk for genuinely separate postings and different country salary bands. Defer pending labelled evidence and measurable shortfall after the first mechanism.
3. **Reserve a portion of the shared request allowance for targeted detail.** This may recover qualified listings that fail inspection after initial discovery. It addresses a different cause and may reduce initial discovery, so measure it independently if traces show repeated budget exhaustion.
4. **Broaden specialty and employer-web queries or provider mix.** This may retrieve postings that never entered the pool. It carries an extra coverage and request cost. Evaluate separately if retained candidates improve but independent-only relevant postings remain out of reach.

## First implementation contract

- Balance the agent-facing Quick batch after eligibility and status ordering. Use the existing identity, location variants, inspector expansion, memory, search provider and shortlist storage mechanisms.
- Keep a stable order within each tier. When a large employer is the only viable source, return the remaining dossiers from that employer in their original rank order. An unknown employer does not share a quota with other unknown employers. A viable listing may outrank a restricted listing under the existing market rules.
- Test first with a crowded source, multiple eligible employers, only one employer, parallel vacancy locations, uncertain eligibility, and a priority boundary. Use the existing lexical ranker and the production Quick replay.
- Gate each accepted quality change on the committed labelled benchmark, the 60-case pin and the full test suite. If a candidate fails, undo that attempt and continue with the other evidence. Follow the repository's PR and review process.

## Experiment plan

- Run at least 50 paired offline trials. Use the five profile families, with ten preregistered scenarios each. Vary candidate limits, source order, crowded employers, cross-market variants, status composition, and low-supply fallback across scenarios. Use the same frozen corpus and labels per control/candidate pair. Record file checksums, rank positions, returned relevant jobs, P@5 and P@10, distinct employers, out-of-market jobs, elapsed time, CPU time, evidence bytes and requests. Report zero network and zero model tokens for offline trials that use neither. Do not equate replay yield with live market yield.
- Interleave live comparisons where providers permit them. Reserve up to fifteen live arm executions across five scenarios: one current installed Quick, one independent source-and-verify search, and one candidate Quick per profile. Use fresh copies of the same starting state. Treat a full Quick pass and its single documented follow-up as one arm execution. Collect exact employer URLs, evidence of role, work mode and location, compensation when published, and duplicate families. Preserve first-batch and final counts.
- Measure live wall time by arm, search/inspection tool calls and queries, provider requests when reported, returned evidence bytes, and per-arm model token classes where metered. Use goal-level usage as a separately labelled aggregate if arm-level usage is unavailable. Use the established blinded labelling and arm metrics where the evidence supports them. Mark unlabelled rows and unavailable measurements explicitly.
- Record an attempt ledger. An unavailable provider removes that source for the run, and the remaining sources continue. Preserve first-party verification and the charter's systemic rate-limit handling. On a pause, continue the offline matrix and code validation. Retry recoverable harness issues with the same scenario identity. Count successful scored trials and failed attempts separately.
- Evaluate the candidate against the independent arm on verified relevant jobs, top-rank quality, ineligible rate, compensation evidence, time and usage. Report wins and losses by profile. A gain in candidate volume alone cannot establish a win. Report which results still depend on source coverage or manual verification.

## Acceptance

The implementation recovers useful review capacity without suppressing eligible distinct postings when supply is thin. Offline results reproduce from the archived inputs and controls. Live comparisons name any incomplete arms and exclude them from win totals. The report states the observation limits and the outcome of every tried hypothesis.

