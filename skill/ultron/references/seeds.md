# Proposing and verifying companies (step 2)

ULTRON searches the job boards of a company inventory ("seeds"). Each run you add companies that fit
the active profile; the CLI checks that their public job board exists and stores the verified ones for
this profile, so later runs reuse them.

## How many and which

- When `run new` printed `seed_deficit` above 0, follow "Seed rounds" below instead of this list's
  count: the CLI tells you how many companies to propose in each round.
- Otherwise propose about `new_companies_target` companies (printed by `run new`). A few extra is fine,
  since some will not resolve. Give `domain` for each: the CLI opens that site's careers page and follows the
  board it links, which is how a proposal without a known board gets verified.
- Run `ultron seeds list --profile <slug>` first. It prints the inventory size, up to 30 sample seeds
  (`linked: true` = already verified for this profile) and `companies`, every company already in the
  inventory (boards of related profiles included). Use the samples as examples of the kind of company
  that fits, and never propose a company listed in `companies`.
- Pick companies that **hire for this profile's roles in its region and sector**. Use
  `criteria.target_titles`, `role_focus_terms`, `sectors` and `location_scope`, then use
  `query_templates.regions` and `localized_titles` for the names employers use in that market.
- In each proposal batch, include sizeable employers that recruit for the function in the target
  market, plus a mix of smaller and mid-size employers. For a role that spans industries, include
  in-house teams at established employers in the sectors the profile permits. Consider company size
  and local hiring presence separately. A regional employer or the local operation of an
  international employer can fit when it hires in the requested region and work mode.
- Within the existing search and proposal budgets, look for the local role title and place together
  with the industry or employer type. Use official careers links or in-scope postings already found
  in the run as evidence. Where sector is open, look for the role on company careers pages across
  several industries. Use technology terms when they describe the role.
- Prefer boards linked from employers? official careers pages where available. Larger employers may use an enterprise
  ATS or run their own careers site. When a board uses an unsupported system, use any individual
  posting found on the employer's careers site through the normal web-search workflow.

## Seed rounds (profiles with a seed deficit)

Bundled packs cover only some sectors and regions (technology in Europe and Latin America, healthcare
in the US and Ireland). A pack of another sector is never queried; a pack of the profile's sector for another
region only fills leftover slots of a fully remote profile and never counts as fitting. A profile with fewer
fitting boards than its preset's `seed_target` (35 `fast`, 75 `balanced`, 100 `deep`, 130 `seed_boost`)
gets the rest from you, in rounds. When no bundled pack fits the profile at all, `balanced` aims at 40
(`packless_seed_target`), because `discover ats` also sweeps the boards of employers that the run's web search
and feeds show hiring for the profile; `seeds plan` and `run new` print the target that applies:

1. `ultron seeds plan --run <run_id>` prints the next round: `ask` (how many companies to propose; it
   already allows for proposals that will not verify), `proposals_file` (the file name to write in the
   run folder), `schema` (a JSON Schema every line must match), `exclude_companies` (already in the profile or
   tried: propose one again only with a different, real board), `full_hosts` (ATS hosts already at the preset's per-host limit: more boards
   there add nothing this run, so prefer other vendors) and `more_rounds`.
2. Write up to `ask` lines (aim for `ask`) to `<run folder>/<proposals_file>`, one object per line, matching `schema`.
   Every line needs `company` plus `ats` + `board` or `careers_url`: look the board up (web search
   "<company> careers", the company's careers page) rather than guessing it. Spread the companies over
   employers that fit the profile's roles, sector and region, as in "How many and which". Prefer
   employers whose openings in the profile's region are mostly in its role family (hospitals and care
   providers for a nurse, not a global pharma board where nursing is a handful among thousands): every
   verified board counts toward the target, but a large off-family board mostly adds postings the filter
   has to discard. Fewer fitting boards is better than padding the round.
3. `ultron seeds verify --run <run_id> --from <run folder>/<proposals_file> --round` rejects the whole
   file, before any request, if a line does not match the schema (fix the lines it names and run it
   again). Otherwise it verifies the companies, skips repeats (a company the profile already has, or a
   board or careers URL tried before) and lines beyond `ask` (`over_ask_ignored`), and adds
   `seed_round` to its output: `fitting_seeds`, `seed_deficit`, `status`, `more_rounds` and `next_ask`.
4. While `more_rounds` is true, go back to 1. Rounds end when the target is met (`target_met`), after
   the preset's `seed_rounds` rounds (`max_rounds`), after a round that added no fitting board
   (`no_progress`), or after a round in which an ATS host blocked the requests and no board was added
   (`host_blocked`). When the plan lists `blocked_vendors`, propose companies whose boards are on other
   vendors: a listed vendor is blocked for the run or paused right now. A paused vendor (Workday,
   Workable) is checked again once its pause ends, so its `vendor_paused` companies may come back in a
   later round even when the list is empty. Tell the user how many
   fitting boards the profile has and, when the target was not met, the remaining deficit. Verified
   boards stay with the profile, so the next run starts with a smaller deficit.

Read `seeds_unresolved.jsonl` after each round. A company that failed may come back in the next round
only with a different, real board (see the reason table below); `budget_exhausted`, `host_blocked`,
`vendor_paused`, `host_budget_exhausted`, `vendor_budget_exhausted` and `page_budget_exhausted` companies were never
checked, are left out of the plan's `exclude_companies` and may come back unchanged.

## Proposal format (JSONL)

One object per line. Only `company` is required; every other field makes verification faster and
more reliable:

| field | meaning |
|---|---|
| `company` | company name (required) |
| `domain` | main website domain, e.g. `example.com` |
| `ats` | ATS name, if known (lowercase; see Supported job boards) |
| `board` | board identifier on that ATS, if known (see below) |
| `careers_url` | a URL of the company's ATS board or one of its postings; or its own careers page (on `domain`), which the CLI opens once to find the ATS board it links or serves |
| `source_url` | with `ats` + `board`: the page where you saw that board linked, normally the company's own careers page (stored with the board as its source) |

```jsonl
{"company": "Example Labs", "domain": "examplelabs.com", "ats": "greenhouse", "board": "examplelabs"}
{"company": "Sample AI", "domain": "sample.ai", "careers_url": "https://jobs.ashbyhq.com/sample-ai"}
{"company": "Demo Robotics", "domain": "demorobotics.eu"}
```

Board identifiers: the company token in the board URL, e.g. Greenhouse `boards.greenhouse.io/<board>`
or `job-boards.greenhouse.io/<board>`, Lever `jobs.lever.co/<board>`, Ashby `jobs.ashbyhq.com/<board>`,
Workable `apply.workable.com/<board>`, Recruitee `<board>.recruitee.com`, Teamtailor
`<board>.teamtailor.com`, Personio
`<board>.jobs.personio.com`. When unsure of the identifier, give the board URL as `careers_url`
instead of `ats` + `board`.

For SAP SuccessFactors, set `"ats": "sap_successfactors"` and name the exact career hostname in `board`
or give its HTTPS URL in `careers_url`. Do not guess a slug. ULTRON verifies a bounded DNS CNAME chain
ending under `jobs2web.com` and only reads the site's robots-permitted sitemap and listed job pages.

Verify:

```
ultron seeds verify --run <run_id> --from <run folder>/agent_proposals.jsonl
```

Output: `{"verified": 7, "new": 6, "unresolved": 3, "ownership_unknown": 1, "wrong_tenant": 0, "unresolved_sample": [{"company": "...", "reason": "..."}]}`.

When `ats` + `board` is given, the CLI checks only that board, and it is **verified** when its public API
answers (even with zero open postings). Give `ats` + `board` only for a board you saw linked from the
company's own careers page (put that page in `source_url`) or that the company names as its own.

When `careers_url` is given (alone or with `ats` + `board`), the name-based slug guesses are skipped too: an ATS
board or posting URL is checked directly, and the company's own careers page is opened once. That page
verifies a board in two ways:

- it links an ATS board directly;
- it is served by Recruitee or Teamtailor on the company's own host (`jobs.acme.com`, `careers.acme.com`):
  the CLI asks that vendor for a few slugs built from the host and company name, and verifies a board only when
  the vendor lists a posting URL on that same host that the page shows. When the page is an expired posting,
  the site's home page is read instead.

When neither is given, the CLI probes slug guesses built from the company name and `domain` on the probed ATSs
(below), then opens the `/careers` page of `domain` once and checks the ATS boards it links (this finds boards
whose identifier differs from the company name). **A guessed board is never verified**, whatever matches: the
slug equals the domain's main label (`acme` for `acme.com`), the ATS reports the same company name, or a
posting title matches. Anyone can register a board at a predictable slug under another employer's name, so a
match only ranks the guess. Only a board linked from the company's own careers page (or served on its host, as
above) is verified.

A guessed board that has open postings is **still stored** (its postings are real, and each result's company
comes from the posting, not from the seed), but it is not counted as verified: it comes back as
`ownership_unknown` (stored under the proposal's name, tagged `ownership:unknown`) or `wrong_tenant` (the ATS
names another company; stored under that company's name, tagged `discovered_via:<your proposal>`). Both are
stored with a low priority (900) so their later yield decides how often they are queried;
`seeds_unresolved.jsonl` shows the board under `candidate` and how it was stored under `stored_as`.

To confirm an `ownership_unknown` board cheaply (one or two requests, no guessing), find the company's own
careers page (web search "<company> careers") and check that it links that board, then send one of:

- `{"company": "Acme", "ats": "recruitee", "board": "acme", "source_url": "https://acme.com/careers"}`
- `{"company": "Acme", "domain": "acme.com", "careers_url": "https://acme.com/careers"}` (the CLI follows the link)

If the careers page neither links nor serves the board, leave the company unverified.

## Supported job boards

21 ATS vendors are supported. Two groups:

- **Probed by slug** (the CLI guesses boards from the company name/domain, in this order):
  greenhouse, lever, ashby, recruitee, teamtailor, personio, pinpoint,
  homerun, breezy, jobvite, bamboohr, jazzhr, factorial.
- **Only via `careers_url` or an explicit `ats` + `board`** (the board needs a host or a vendor-specific
  locator that cannot be guessed, or guessing would cost too many requests): workday, sap_successfactors, icims, taleo,
  hirehive, occupop, candidatemanager, and workable (guessed Workable accounts make it rate-limit every
  account for the rest of the run, so give `ats: workable` + `board` when you know the board). A HireHive board is the tenant's own subdomain
  (`https://<board>.hirehive.com/`), often linked from a small employer's careers page; propose it as
  `{"company": "...", "ats": "hirehive", "board": "<board>"}`. Occupop and CandidateManager boards are opaque
  tokens: propose the board's URL as `careers_url`, exactly as the careers page links or embeds it
  (`https://api.occupop.com/api/jobs-frame/<token>`, or
  `https://www.candidatemanager.net/cm/p/pJobs.aspx?mid=<mid>&sid=<sid>`), or the careers page itself when it
  embeds the board. A single posting link (`https://api.occupop.com/shared/job/...`) does not name a board.
  Keep the token's upper and lower case as written.
  For these, search the web for the company's careers page, then propose it with its URL, e.g.
  `{"company": "Big Bank", "careers_url": "https://bigbank.wd3.myworkdayjobs.com/en-US/External"}`.

A proposal on an ATS outside the 21 (a custom careers site, an unknown vendor) comes back as
`vendor_not_supported_yet`, or `no_board_found` when nothing was found at all. Those companies can
still contribute postings through web search in step 3.

## One file per run

Put all of this run's proposals in one file and call `seeds verify` once. Each call has an overall
request budget (`max_pages` + 2 x `max_seeds_per_run` of the preset; about 300 requests with `fast`).
A proposal with a known `ats` + `board` (or a `careers_url` on the ATS) costs about 1 request, a careers page
1 more (up to about 7 when a vendor serves it on the company's host); one
without costs up to 5 guesses on each of the 14 probed ATSs (about 22 requests per guess). If the budget runs out, the remaining companies
come back as `budget_exhausted`; verify those again in a new call, which starts with a fresh budget.

Give `ats` + `board` or `careers_url` whenever you know them; it is cheaper and more reliable.

## Handling unresolved companies

Read `<run folder>/seeds_unresolved.jsonl` (small: one line per failed company, with `reason` and
your original `proposal`). It is **rewritten** on every `seeds verify` call, so read it before the
next call.

| reason | what to do |
|---|---|
| `no_board_found` | Search the web for "<company> careers" / "<company> jobs" and look for a link to a supported ATS (including the careers-URL-only vendors); if found, retry with `ats` + `board` or `careers_url`. Otherwise drop it. |
| `vendor_not_supported_yet` | The company uses an ATS outside the 21. Drop it for now (its postings can still arrive through web search in step 3). |
| `budget_exhausted` | That call's overall request budget ran out. Verify the affected companies again in a new call. |
| `host_budget_exhausted` | The call's request budget for that ATS host ran out before the board was checked. Verify the company again in a new call. |
| `vendor_budget_exhausted` | The run's request cap for that ATS vendor (all its hosts together) left no room for verification: verification may use half of it, discover gets its own part after it, and fetch keeps at least a quarter. Keep the company: it can be verified in a later run. |
| `page_budget_exhausted` | The company's careers page was not opened: one call opens at most 10 careers pages (2 per site), those of proposals with a `careers_url` first, then those without an `ats` + `board`. Verify the company again in a new call, or give its ATS board as `ats` + `board`. |
| `board_not_found` | The `ats` + `board` you named does not exist (or the ATS board in your `careers_url`), and the call's page budget left the company's careers page unchecked. Find the right board on the company's careers page and retry with the corrected `ats` + `board` or `careers_url`; do not repeat the same board. |
| `unverified_successfactors_host` | The DNS of the SuccessFactors `board` host does not show it is served by SAP SuccessFactors, so the host was not requested. Look for the company's board on another supported ATS (its careers page may link one) and retry with that `ats` + `board` or `careers_url`; otherwise drop it. |
| `host_blocked` | The ATS host, or other hosts of the same vendor, kept answering "too many requests" (or "forbidden"), so the board was not checked; the CLI stops calling that host for the rest of the call, and that vendor for the rest of the run. Keep the company and verify it again in a later run; do not drop it. |
| `vendor_paused` | The vendor (Workday or Workable) answered "too many requests" and is paused for a minute or more, so the board was not checked in this call. Propose it again unchanged in the next round or call. |
| `invalid_board` | The `board` is not a valid identifier for that ATS (a slug for most vendors; for workday, icims and taleo, a host on the vendor's own domain plus an optional path). Retry with the board's `careers_url` (or the company's own careers page, which the CLI follows to its board). |
| `unparseable_board` | The board page loaded but no listings could be read (e.g. a script-rendered Taleo career section). Drop it; its postings can still arrive through web search. |
| `ownership_unknown` | A guessed board answered (see `candidate`) and was stored tagged `ownership:unknown`; a guess never verifies, even when its slug is the domain's main label. Optional: confirm it as described above (an `ats` + `board` proposal for a board the company's own careers page links, with that page as `source_url`, or that page as `careers_url`). Retrying with the same fields only repeats the guesses. |
| `wrong_tenant` | The guessed board belongs to another company (stored under that company's name). To find the proposed company's own board, look for its careers page and retry with that board; do not retry the `candidate` board. |
| `invalid_proposal` | The line had no `company`. Fix it. |

Put retries in a new file (e.g. `agent_proposals_retry.jsonl`) with only the corrected companies.
Do not spend more than one retry round per company; an unverified company is not a failure of the
run. Report to the user how many companies were added.

`discover feeds` (step 4a, run by `ultron run sweep`) also writes company names it found to
`seed_proposals_from_feeds.jsonl`, in this same proposal format. The sweep verifies them; after `discover feeds` on its own, pass that file directly to `ultron seeds verify --run <run_id> --from <run folder>/seed_proposals_from_feeds.jsonl --limit <new_companies_target>`
instead of copying a subset (`--limit` defaults to the run's `new_companies_per_run` for that file).
The limit takes lines in this order: first those whose `title` (the feed posting that named the company) fits
the profile's roles, then those with a `domain`, `ats` + `board` or `careers_url`, then the rest, keeping the
file order within each group. Within that limit, a line with only a company name is checked only when its
`title` fits the profile's roles: its board can only be guessed, and a guess never confirms it. The output
counts the other lines in `skipped_no_demand`.
A slug match, a vendor-reported name, or a matching job title can rank a candidate but cannot confirm the employer. A careers page on the employer's own site can confirm its ATS board through a direct link, or by being served by that board's vendor on the employer's own host. Discovery can check up to five previously confirmed employer sites for a live board on another vendor after a 404 or a blocked host or vendor, within the same request budget. A recovered board is added to the inventory. The original board remains available for a later run.
Results from a board are labelled "Unverified employer" unless one inventory row confirms that board for the same company: an `ats` + `board` or ATS-board URL proposal, a link from the employer's own careers page, or a bundled pack row. Rows saved before the verification method was recorded count as confirmed only when their `source_url` links to the same ATS board. Re-verify any other old board with `ats` + `board` to remove its label.

Boards verified from a file named `seed_proposals_from_feeds.jsonl` are stored with
`source_type: feed_company`, or `feed_hint` when the board lists the feed posting that named the
company (queried right after `agent_generated` boards); boards from any other file are stored as
`agent_generated` and are queried first in later runs.
