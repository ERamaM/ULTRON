# Searches & Presets

## How a Search Run Works

Every ULTRON search moves through seven staged steps inside `$ULTRON_HOME/runs/<run_id>/`, so partial progress is resumable and prerequisite order is enforced automatically:

```mermaid
flowchart LR
    P["1. Profile & Plan"] --> S["2. Company Seeds"]
    S --> F1["3. Structured Feeds"]
    F1 --> W["4. Web Queries"]
    W --> A["5. 21 ATS APIs"]
    A --> F2["6. Fetch & Filter"]
    F2 --> E["7. Eval, Ledger & Export"]
```

1. **Create the run (`ultron run new --profile <slug> --preset <name>`):** Loads your profile, calculates how many fitting company boards already exist in the seed inventory (`eligible_seeds` / `fitting_seeds`), and prints your query plan (`query_plan`, also stored in the run's `run.json`) plus any `seed_deficit`.
2. **Propose & verify companies (`ultron seeds plan` -> `ultron seeds verify`):** If your profile has fewer fitting company boards than the preset's `seed_target`, the agent proposes candidate employers and domains in rounds. The CLI probes public careers pages/ATS endpoints (`Greenhouse`, `Lever`, `Ashby`, `Workday`, and 18 more) and stores the live boards (`VendorScopedClient` prevents SSRF and tracks vendor health). A board counts as verified only when the agent names it (`ats` + `board`) or the company's own careers page links it or serves it on the company's own host. A board found by guessing a slug is stored but never verified, even when the slug matches the company's domain; its results are labelled "Unverified employer".
3. **Structured feeds (`ultron discover feeds --run <run_id>`):** Pulls structured feeds and remote-company lists configured in [`skill/ultron/data/feeds.yaml`](../../skill/ultron/data/feeds.yaml) to extract additional candidates and seed hints.
4. **Web discovery (`ultron candidates add --run <run_id> --from <jsonl>`):** Your agent runs the preset-capped search queries (plus ATS `site:` queries on cold-start profiles with fewer than 15 fitting seeds) and feeds discovered job links cleanly into the run.
5. **ATS board crawl (`ultron discover ats --run <run_id>`):** Queries the live APIs/job boards of every verified company linked to the profile, respecting per-host and per-vendor rate budgets.
6. **Fetch & deterministic filter (`ultron fetch` -> `ultron filter`):** Downloads full job descriptions and scores them deterministically against title exclusions, seniority, language, geography/remote rules, and role keywords—partitioning candidates into `kept`, `ambiguous`, and `discarded` (saving borderline non-hard-evidence discards whose ambiguity score meets `llm_ambiguity_threshold`, up to 20 per run).
7. **Evaluate & finalize (`ultron evaluate` -> `ultron finalize`):** Your agent scores borderline `ambiguous` postings against the profile rubric, and `finalize` merges verdicts, ranks kept roles, records occurrences in the SQLite ledger (`$ULTRON_HOME/ultron.sqlite3`), and emits `results.md`, `results.json`, plus optional `.xlsx` and `.html` exports.

## Search Presets Explained

Search presets control **how wide ULTRON casts the net**, **how many requests/pages it fetches**, **how aggressive borderline rescue is**, and **how many companies it tries to discover**.

| Preset | Min / Max Roles | Max Pages | Max Seeds | Web Queries | Ambiguity Threshold | New Companies Target | Seed Target (Rounds) | Per-Vendor Request Cap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `fast` | 3 / 5 | 70 | 120 | 20 | 55 | 10 | 35 (2 rounds) | 120 |
| `balanced` | 15 / 250 | 1000 | 600 | 40 | 50 | 25 | 75 (3 rounds) | 400 |
| `deep` **(default)** | 15 / 250 | 4000 | 1000 | 120 | 45 | 60 | 100 (3 rounds) | 1200 |
| `seed_boost` | 15 / 250 | 4000 | 1000 | 220 | 45 | 120 | 130 (4 rounds) | 1200 |

### When to Choose Each Preset

- **`fast`:** Quick smoke test or daily delta check on an already well-seeded profile. Fetches at most 70 pages, stops once up to 5 top roles are found (`min_roles: 3`, `max_roles: 5`), and only asks for 10 new companies.
- **`balanced`:** Shorter sweep when time or token cost matters more than coverage—queries up to 600 seeds, 40 web queries, 1,000 fetched pages, and targets 75 fitting boards (adding up to 25 new companies if needed).
- **`deep` (default):** The standard Full sweep, for maximum market coverage. A live comparison on 2026-12-04 showed `balanced` leaving most verified boards unqueried, so `deep` became the default. Raises page fetch cap to 4,000, web queries to 120, vendor cap to 1,200, lowers `llm_ambiguity_threshold` from `50` to `45` so more borderline postings reach agent review, and aims for 100 fitting seeds (up to 60 new companies).
- **`seed_boost`:** Designed for brand-new profiles, underrepresented regions, or niche role families that lack pre-bundled companies. Runs up to 220 web queries and 4 seed-discovery rounds aiming for 130 fitting boards and up to 120 newly verified companies.

### What Key Preset Columns Mean

- **Max Pages (`max_pages`):** Cap on the candidates `fetch` reads, failed reads included; a posting built from its board or feed listing without a request takes a slot too, so `fetched` plus `failed` reaches the cap before any candidate is `capped` (a posting skipped because its vendor's budget ran out does not count; ATS API JSON calls are additionally governed by `max_requests_per_host`, `max_requests_per_vendor`, and overall run client budget `max_pages + max_seeds_per_run * 2`). `fetch` reads candidates whose listed title already shows the profile's role family first, so when the cap is hit it drops the least relevant ones.
- **Max Seeds / Seed Target (Rounds):** `max_seeds_per_run` is a ceiling (not a target) on how many boards `discover ats` queries; it lists them in parallel, one lane per ATS vendor, so a slow or paused vendor only delays its own boards; `seed_target` is the desired count of fitting verified boards before crawling, populated across up to `seed_rounds` agent proposal rounds. When no bundled seed pack fits the profile, `packless_seed_target` applies instead when it is lower (40 in `balanced`), since `discover ats` also sweeps the boards of employers that the run's web search and feeds show hiring for the profile.
- **Ambiguity Threshold (`llm_ambiguity_threshold`):** Heuristic score threshold (out of 100) for rescuing borderline evaluator discards without hard exclusions (`expired_or_closed`, `location_excluded`, `outside_ats_allowlist`) into `ambiguous` review instead of final discard. Lowering it (e.g., `45` in `deep`) lets the AI agent review more edge cases.
- **New Companies Target (`new_companies_per_run`):** Maximum new employers to verify and add per run to grow your local seed inventory over time. Boards that a web-search hit or feed posting of the profile's roles points to are verified first and do not count toward it.

## Customizing Preset Limits

When creating a saved search, you can override individual preset keys with `--override KEY=VALUE`:

```sh
ultron saved-search create weekly-deep --profile my-profile --preset deep --override max_pages=1500 --override llm_ambiguity_threshold=42
```

Every override key, type, and bound is validated (`PresetOverrideError` if invalid).

## Diagnosing Missed or Dropped Postings

If an expected job URL did not appear in your final shortlist, inspect which exact filter or stage dropped it:

```sh
ultron diagnose "https://boards.greenhouse.io/company/jobs/12345" --profile <slug> [--run <run_id>]
```

Add `--no-fetch` to replay strictly against cached data without making a network request.

Next: [Unattended & Scheduling](unattended-and-scheduling.md).
