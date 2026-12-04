# 44 - Multilingual query coverage

## Objective

A Spain-based search should retrieve relevant Spanish and English vacancies compatible with the
same work-location requirements. Search language, the language of a posting, languages required
on the job, and where the employer hires are separate facts. Prefer an original application
link and count equivalent translations as one vacancy. Explicit profile choices and exact
query overrides retain their current meaning.

Use the same five saved profiles as the previous comparison. The four Spain and Europe profiles
use Spanish and English as target discovery lanes. The LATAM profile also exercises inferred
Portuguese and tests that expanding Spanish does not crowd it out. Keep the saved work-mode,
region, role and seniority criteria. Search queries use those criteria without sharing CV data.

## Observed mechanism and candidate strategies

The current 20-query Quick plan reserves seven localized queries for the Spain-based profiles.
In both the full-stack/data and materials profiles, all seven use the same local title. The
localized planner iterates one exact title over the full region list and immediately spends
a second query on each title-region pair scoped to an ATS. Other requested titles can exhaust
the local budget before reaching either broad web or an ATS.

1. Within the same localized budget, cover additional role families before repeating one
   title over secondary cities and host scopes. Preserve the first broad localized query,
   broad and ATS-scoped coverage, regional options, and spacing across configured languages.
   Keep the existing English plan and quota. Try this first because the current plans show
   actual role starvation at the normal cap.
2. Keep a distinct Europe-wide query opportunity when a Spanish market coexists with an
   explicitly eligible wider region. Changing where jobs are searched can affect geographic
   precision, so separate this experiment from role breadth.
3. Add a hybrid search lane for industry titles normally written in English within an otherwise
   Spanish vacancy. Compare this with native-language role coverage, and use existing role and
   specialty terms before adding translated phrases.
4. Admit locally shaped employer vacancy URLs only when the exact route is supported by
   first-party examples and an index fallback stays out. Measure this separately if raw hit
   traces confirm URL admission is the limiting stage.

## Experiments and gates

- Freeze at least 50 paired scenarios across the five families before scoring. Include Spanish-
  and English-only exposure, LATAM Portuguese pressure, explicit opt-out, manual override,
  duplicate provider hits, language mirrors, exact ATS identity, uncertain working language,
  and mismatched geography. Use matching provider outputs defined from a fixed synthetic
  corpus, record the rule assigning hits to queries, and run production Quick with provider
  and employer HTTP boundaries mocked. Report a secondary English-only ablation separately.
  The Full planner gets a query-only check on the same fixtures.
- Run a fresh live main control, current candidate and independent search for each profile
  under the repository budget. Use fresh copies of the same starting ULTRON_HOME. Archive
  actual queries, provider hits, selected targets, the pre-export review pool, and time and
  HTTP attempt counts where available. Continue after isolated provider blocks under the
  charter. Do not retry denied hosts in the same arm.
- Before comparison, adjudicate verified unique vacancies with a common geography,
  role and seniority rubric. Record the posting language from substantive first-party text.
  Record explicitly mandatory working languages separately. Keep unknown evidence visible
  and distinguish employer-country scope from the language of its posting. Record published
  compensation separately. Report verified totals, different role families and employers,
  first-five and first-ten results, and what each method uniquely recovered.
- Measure elapsed time, CPU time, evidence bytes, web queries, ATS and employer calls, and
  metered model usage. Mark a meter missing when it isn't available for a particular arm.
  Frozen results establish causal query-plan effects against their fixed corpus. Interpret
  the live arms as one observed run per method/profile and account for provider drift.
- Keep a quality change only if it improves unique localized recall in the controlled
  tests without a material loss of English coverage or eligible top results. Run the
  labelled benchmark, 60-case pin, architecture checks and full suite. Follow the
  repository review and pull-request workflow for accepted changes.

## First implementation boundary

Build the Spanish and other localized candidates with the current vocabulary and provider
interfaces. Change their ordering, not the language inference, locale quota, existing
explicit query behavior, profile schema or application verification rules. First test the
limited Quick and Full plans with several requested role families in several cities, and
the single-title and multilanguage paths.

## First controlled result

The 60 paired Quick fixture runs returned 156 to 177 relevant vacancy observations across the
five profiles. All 21 gains were Spanish-language postings. No relevant English postings were
lost against the current multilingual control. Fixed-slot P@5 rose from 52.0% to 58.3%.
The query count stayed at 1,115 and the off-scope result count stayed at 20. Simulated inspections
increased from 201 to 223. The Full query-only replay exposed 17 more relevant fixture postings.
A separate localized-expansion-disabled diagnostic returned 118 observations, including some
Spanish postings from titles that were already stored in the profile. The fixtures model fixed
provider responses, so the results measure planning against that corpus.

## Spanish employer paths and job-board categories

The direct application for a verified recruiter vacancy uses
`/oferta-de-empleo/<vacancy-slug>`. Quick rejects this route on an ordinary recruiter domain.
A different employer publishes its vacancy under the ambiguous `/ofertas/<slug>` path.
Recognize the explicit singular employment route as a candidate, while leaving the ambiguous
generic offers route to existing employer-specific or structured evidence. Exclude the bare
singular route, which contains no vacancy identifier.

The current Spanish control's indexed hits included InfoJobs category pages admitted as
employer pages. Classify that domain as an aggregator, reject its `/ofertas-trabajo` category
routes, and preserve individual listings as leads whose employer destination must verify.
Use the established aggregator resolver. The observed paths justify the classifier correction;
an exact URL absent from the provider's recorded hit set does not establish a live loss at
the classifier.

Compare the exact production gate and Quick fixture output before and after the path change.
Include first-party and recruiter vacancies, bare indexes, misleading commercial offers,
individual aggregator pages, and unchanged English and ATS URLs. Gate the second change
separately. The live budget is reserved for the five matched comparisons of the first change.

The frozen URL holdout matched 35 of 35 Quick web labels and 16 of 16 Scout labels, up from
22 and 8. The 60 original query pairs reproduced unchanged quality results. The Quick
integration fixture inspected the direct employer vacancy and made no request to the category
page. This establishes URL handling on fixed inputs.

## Spanish closed-posting notice

Both live mid-level runs marked a SmartRecruiters dossier open while its captured body
explicitly said `Este empleo ya no está disponible`. Add the scoped posting phrase to the
shared closure signal used by extraction and status checks. Preserve open postings that use
the same unavailability wording for forms or other materials. Confirm the transition in the
production inspection path against a synthetic rendering of the observed notice.

Review found that a conditional introduced by Spanish `si` can include the same words without
asserting closure. Extend the existing bounded same-clause conditional check to cover `si`.
A comma after affirmative `sí` separates it from the explicit notice.
