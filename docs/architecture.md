# Architecture

The `ultron` package lives in `skill/ultron/scripts/ultron`. It is split into packages by
responsibility, and the dependencies between them point one way. `tests/test_architecture.py`
enforces the rules below on every import.

## Packages

| Package | Responsibility |
|---|---|
| `cli.py` | Entry point: builds the argument parser from `commands/` and dispatches. |
| `commands/` | One module per command group (`ultron cv`, `ultron runs`, ...) plus `output` (JSON output and errors). A command parses arguments, calls domain code and prints the result. |
| `infra/` | Network and host plumbing with no ULTRON domain knowledge: the HTTP client (`net`), shared host pacing and exact-host request policies (`host_gate`), SSRF guard (`urlpolicy`), pinned DNS transport, loopback HTTP access, local SearXNG management (`searxng`), portable loopback port selection (`searxng_ports`) and platform-specific Docker startup (`docker_runtime`), atomic filesystem & link helpers (`fs`), cross-process shared and exclusive locks (`file_lock`) with lease retirement during full uninstall, local DOCX-to-PDF rendering (`docx_pdf`), bounded PDF-to-PNG rendering (`pdf_raster`), OOXML builders (`ooxml`), data folders (`home`), agent platform paths (`platforms`) and a read-only view of installs (`installs`). |
| `core/` | Domain logic that reads no run state: models, run presets, ATS clients for the 21 supported vendors (SuccessFactors uses exact DNS-verified hosts and robots-permitted sitemaps), job identity including historical retired-board keys, and board-key resolution (`ats/board_key`), extractors, feeds (with the public job APIs searched by role in `feeds/role_search`, the credit their terms ask for in `feeds/attribution`, and the Himalayas job fields its bundled feed and role search share in `feeds/himalayas`), rules (explicit workplace language requirements in `rules/language_requirements`, geography data such as the major-city country table in `rules/city_countries`, and seniority levels read from experience requirements and level words in `rules/seniority_levels`), decisions, ranking (including factual lexical pre-ranking in `ranker/lexical`) and Markdown rendering. |
| `profiles/` | Search profiles: loading and saving (`store`), conversational edits (`edit`), shared role families for the watch and for reusing other profiles' verified boards (`families`), and replaying a run with a draft profile (`explain`). |
| `cv/` | CV parsing (`extract`, `docx_reader`, the sandboxed PDF `worker`) with shared private content-addressed inspection reuse (`extraction_cache`), DOCX pagination with a PDF reference and metadata fallback (`docx_pages`), ATS-safe layout settings and applied Word styles (`layout_profile`, `docx_layout`), local document previews (`preview`), the ATS audit (`ats`, `ats_target`, `ats_requirements`), experience timeline (`experience`, `experience_terms`), truthfulness and claim attribution (`truth`, `claim_attribution`) and the `.docx` writer. |
| `cover_letter/` | Cover-letter brief preparation and source-scoped posting evidence (`evidence`), draft parsing (`draft`), bundled & custom `.docx` template rendering, truthfulness check and builder. |
| `salary/` | Salary estimation (estimator), disclosure extraction and display formatting (disclosure, display), and run-local market observations (observations). |
| `storage/` | Persistent state under the ULTRON home: the job ledger, run folders, transactional report publication (`run_publication`), saved searches, review states, maintenance (purge, export), the memory of agent verdicts (`scout_memory`) and the watchlist with its pending postings (`watchlist`), and bounded closure snapshots (`watch_digests`). |
| `seeds/` | Company seeds: the inventory and bundled packs with per-board ownership confirmation (`inventory`: a row that confirms a board confirms it for every row of the same company), the auto-seed file (retired vendors are visible only for discovery skip reports), company and domain names, board ownership (`ownership`: tenant claims, guessed slugs and copied titles only rank unconfirmed candidates), verification, employer-hosted boards (`custom_domain`: a careers page a vendor serves on the employer's own host is confirmed only when the vendor lists a posting URL that page shows), seed-generation rounds and bounded first-party board recovery (`recovery`). |
| `core/discovery/` | Full sweep query planning and the profile work-mode search term (`query_plan`), the role-family titles that make an employer a demand-pull target and the boards they point to (`demand`) and deterministic local market, role-title and query expansion shared with Quick search (`localized_queries`, `localization_data`), and the sites ULTRON never requests because their terms forbid automated access (`blocked_sources`). |
| `core/web_search/` | Profile-driven query plans, keyless SearXNG and DuckDuckGo adapters, provider selection and search result deduplication. |
| `stages/` | The search pipeline (discover, feeds, fetch, filter, evaluate, finalize, with `final_helpers` shared by both finalize paths for follow-up actions and coverage support), the unattended run, the per-run HTTP client factory, the checkpoint that lets a fetch cut short resume (`fetch_progress`), the Greenhouse postings `fetch` builds from their board listing with no request (`board_listing`), employer expansion: verifying search proposals and employer careers pages with demand boards first, and gating feed company hints (`expansion`), and what the agent toolkit builds on: find resolution (`scout_resolve`), recording judged postings (`scout_finds`, `scout_verified`) and finalizing a saved shortlist (`scout_finalize`), the bundled feed sources (`feed_sources`), the role-searchable job APIs and keyless feeds with their cache (`role_feeds`), the per-source API request limits every run client charges each attempt against, under a cross-process lock (`request_limits`), the watched boards (`watch_boards`) and the agent-free day-2 watch (`watch`). |
| `toolkit/` | The agent toolkit: compact posting dossiers (`dossier`), optional bounded views (`compact_evidence`) using source eligibility quotes from `core/rules/eligibility_evidence`, ATS board listing and the fast company board lookup (`boards`), keyless multi-source gathering and SearXNG availability gate (`gather`) and aggregator clues (`aggregators`), `inspect` (many postings, boards and companies at once, with bounded reuse of recent gather evidence from `evidence_cache` and a cache for saving) `shortlist save` (the agent's judged rows finalized with memory, history and exports) (`shortlist`) `search` (the watch's pending postings, watched and eligible inventory boards and role-searchable job APIs) (`search`) and the stdio MCP server exposing them (`mcp_server`) with budgeted inline dossier output (`mcp_output`) and a shared per-profile vendor budget through shortlist save. The CLI persists interactive host and vendor budgets by profile in `search_budget` using an exclusive lock. |
| `exports/` | Read/view exports: shared export sanitization (`sanitize`) and display rules (`view_model`), the Excel workbook (`xlsx`, `xlsx_dashboard`, `xlsx_styles`), the offline HTML report (`html_report`, `html_assets`), and the loopback SQLite viewer (`web_data`, `web_queries`, `web_watch`, `web_server`) with optional edits (`web_api`). |
| `diagnostics/` | `doctor` (installation checks) and `diagnose` (run diagnostics). |
| `update/` | Release lookup and notices (`notice`), installed copies (`copies`), the installer command lines (`installer`), the release archive download (`archive`) and the orchestration (`prepare`). |
| `migrations/` | One-off imports from older projects (MARK III). |

The viewer's `exports/web_static/` assets use ES modules with no build step. `app.js` owns state, filters, tabs, and keyboard shortcuts.
`views.js` renders Cards, Table, and details, and exports CSV and URLs. `kanban.js` renders the review pipeline.
`actions.js` sends authenticated edits, `charts.js` renders the summary and Watch & Salaries, and `history.js` renders the other ledger tabs.
`dom.js` holds shared DOM primitives. Styling is split across `app.css`, `views.css`, and `kanban.css`.

## Rules

- `infra` imports nothing else from `ultron`.
- `core` imports only `core` and `infra`.
- Only `cli.py` and `commands/` import `commands/`. Logic that another module needs belongs in a
  domain package, not in a command (for example the web-search query plan lives in
  `core/discovery/query_plan.py`).
- No module grows past 1,000 lines. Split a module by responsibility before it reaches that size.
- A package's `__init__.py` is empty unless it is a documented facade. `seeds` is one: it
  re-exports the public names of its modules. Patch a function where it is defined (for example
  `seeds.inventory.packs_dir`), not on the facade.
- Modules locate bundled files from the package root (`ultron.__file__`), never by counting parent
  folders of their own file, so they can move between packages.
