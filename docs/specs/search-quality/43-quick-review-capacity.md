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


## Iteration 1 finding and narrower candidate

The first fifty matched replays improved top-ten employer breadth from 4.92 to 6.30 and relevant requisition families from 7.20 to 7.88. Aggregate lower-bound P@5 moved from 0.924 to 0.916. Broad employer deferral is therefore not accepted on this evidence.

Compare title-family deferral with the same frozen inputs. A family requires the same normalized employer and a title matching after removal of explicit location-only suffixes or known work-mode noise. Use structured location evidence or recognized country terms to decide whether a delimited tail is geographic. Keep specialty, level and product-team suffixes. Retain every posting identity, prioritize existing market and read tiers, and spill into deferred rows when supply is thin. This narrower hypothesis should recover positions occupied by location-targeted reposts without promoting unrelated employers over genuinely different roles.

A second frozen comparison showed that the initial production candidate recognized titles with a
city and country suffix, but missed a city-only suffix when the board location read `city, country`.
Compare the suffix to whole structured locations and their comma-separated components. Preserve
earlier separators so `Engineer - Platform - Madrid` aligns with `Engineer - Platform` and stays
distinct from `Engineer - Security`.

The corrected production implementation recovered relevant families in five of fifty paired
fixtures. Means moved from 7.20 to 7.62 distinct relevant families and 4.92 to 5.36 employers in the
first ten positions. P@5 stayed at 0.924. Raw P@10 moved from 0.790 to 0.782 in aggregate, driven
by a finance fixture where four duplicate, relevant location rows gave way to one distinct relevant
family and other available rows. Elapsed time moved from 68.66 to 74.22 ms per offline run.

## Error-page finding

An observed Workable result pointed to /oops and was presented as an open posting. Test the narrow vendor-specific terminal route before parsing the returned title. Treat it as unreadable rather than evidence of closure. A generic title blacklist would create false exclusions, and requiring structured posting metadata would lose valid employer listings. Test an otherwise normal application URL redirecting to the error route and a similarly named page on an unrelated domain.

## LATAM aggregator index finding

The live LATAM runs presented category pages on hiring.lat as open postings. One category page
took a top-five position ahead of a verified backend vacancy. Recognize the known portal and reject
its category routes at URL classification. Keep single-vacancy links from that portal as aggregator
leads and require their employer destination before reporting them. A global /jobs/ rule would
drop real employer vacancies, and treating the category as a single aggregator lead could select an
unrelated vacancy from many links. Compare the archived top ten after removing the confirmed
index pages and report that exercise as an offline counterfactual.

## Identical board evidence in the first five

Both live Senior AI arms used two top-five positions for one employer's title with identical
2500-character role evidence and overlapping eligible countries. A three-per-family soft limit
does not address two copies. Compare three options. A tighter family cap can recover more space,
but the cap of two reduced P@5 in the frozen comparison. Finalize-time deduplication acts
after the review positions have
already been consumed. Defer the second copy during review when the employer, title family, ATS
board, substantive role excerpt and displayed salary text match, and the postings name at least one
shared location component. Require 200 characters of role evidence to avoid grouping short
boilerplate. Keep distinct scope or pay variants in the normal ordering. Preserve each identity
and spill the deferred postings when slots remain.

Test the exact captured duplicate offline and a separate holdout covering copy volume, pay,
location, missing evidence, mixed boards, and genuine role differences. Require an increase in
distinct relevant opportunities or unchanged results, preserve eligibility and compensation
evidence, and measure top-five quality and cost. Preserve the earlier matrix and charter gates.

The exact production rule improved four of fourteen separately frozen holdout cases by one
distinct relevant opportunity and left ten unchanged. Test cases retained all posting identities
and kept valid pay, board, and location distinctions. Applying only the copy-deferral ordering to
the archived Senior AI results moved one additional confirmed match into the control's first five
and first ten. The candidate's archived first-five and first-ten counts stayed the same. This was
an offline use of previously gathered results.

A recheck of all fifty original fixtures rejected the first identical-evidence variant. Raw P@5
fell from 0.924 to 0.916 because it postponed explicit city titles in the finance fixture after
one city, leaving some low-quality alternatives in the first five. Distinct relevant families
still increased. Narrow the identical-evidence signature to matching display titles normalized
for work mode and punctuation noise, with their geographic suffixes intact. Leave explicit city
variants to the earlier three-per-family rule. The observed Senior AI duplicates have the same
display title, so they still exercise the narrower hypothesis.

The exact-display-title variant returned the same ordered IDs as family-only deferral in all
fifty runs. It retained the four improvements in the fourteen holdout cases and the same Senior
AI archive result. In the final interleaved fifty-case run, mean elapsed time was 61.32 ms for
control and 66.80 ms for the full candidate. The median paired increase was 4.22 ms. Both arms
made zero network requests and used zero model tokens.

Review reproduced two additional boundaries. When Workable's HTML ends at the error route, try
the existing vendor API for the exact board and shortcode. A populated API response can verify
the original posting independently of the HTML. Missing API evidence leaves the result
unreadable. For identical-evidence deferral, normalize display-title case, accents and
whitespace and retain parenthetical geography and work-mode wording as well as dashed suffixes.

A second run after review reproduced all fifty candidate rank lists and all fourteen holdout
results exactly. The final paired mean elapsed was 60.65 ms for control and 64.18 ms for the
candidate. The median paired increase was 3.59 ms.

A reviewed title may name a specialty and a market in the same suffix, for example
`Engineer - Platform, Spain`. Preserve the specialty. Drop the whole suffix only when the
structured location or a recognized country and locality support that reading. Otherwise strip
the final recognized market and retain the other text. Where the listing supplies only a generic
work mode as its location, use the existing geography vocabulary to recognize covered locality
names. Keep ambiguous locality or specialty names available for review.

