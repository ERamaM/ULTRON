# Commands

Use `ultron cv audit <path> --preview` to get the audit, extracted text, detected layout, and
local preview images in one call. For a standalone preview use `ultron cv preview <path>` with
optional `--out-dir`, `--dpi`, or `--max-pages`. For delivery, both `build-docx` commands can
verify claims and render pages together with `--strict --preview`.
See the CV and cover-letter references for visual review steps and layout options.

Users can drive ULTRON with short commands grouped in five areas. A command is the words after the skill's name,
however the platform invokes the skill: `/ultron jobs new` (Claude Code), `$ultron jobs new` (Codex), or a plain
message such as `ultron jobs new` (OpenCode, Antigravity, or any agent that loads skills by itself). Treat all of them
the same way. Matching is case-insensitive and also accepts the user's language for the same word when the intent is
clear (for example `ultron new openings` = `jobs new`).

Anything that is not a command (for example `ultron find data roles in Madrid`) is a normal request: handle it
with the matching intent in SKILL.md.

## Shortcut reference

Use this table to interpret shortcuts the user already knows. For general help, follow the
conversational walkthrough in SKILL.md. Show syntax when the user explicitly asks for it.
A group without an action runs its default (marked "default").

```
ultron search [profile] [preset]      choose Quick search or Full sweep
       search quick [profile] [preset] heuristic-only search, no web search or evaluation
       search watch [profile]         re-check the watched boards with no agent
       search saved [list|run|create|delete] [name]
ultron profile                        list profiles (default)
       profile show <profile>
       profile cv <path>              CV -> proposed profile -> user review -> save
       profile new                    interview -> proposed profile -> user review -> save
       profile edit <profile> [what]  change a profile in conversation, preview, confirm
       profile undo <profile>         restore the version before the last change
       profile companies [profile]    verified companies for a profile
ultron salary [cv|profile]            estimate expected salary from CV experience + market research
ultron cv audit <path>                audit CV formatting/ATS compatibility and build clean .docx
       cv optimize <path>             optimize CV truthfully for ATS and generate clean .docx
ultron jobs [filter]                  list saved jobs (default)
       jobs new                       jobs new since the last run
       jobs mark <job> <state> [note]
       jobs why <url>                 why a job did not show up
ultron runs                           list past runs (default)
       runs show <run>
       runs excel [run]
ultron system                         installation and network check (default)
       system data [status|check|backup|restore|cleanup|delete-run|purge]
       system update [version]        update ULTRON to the latest (or given) stable release
```

## What each command does

Run the CLI as SKILL.md explains (path from `RUNTIME.md`, one JSON object per command). For listing commands, show
the JSON as a short table or list in the user's language; never paste raw JSON unless asked.

### search

- For a generic search, ask in the user's language whether to run **Quick search** (~2–3 minutes,
  SearXNG, feeds and about 40 ATS boards), **Index search** (~5–10 minutes, recommended: open postings judged from the
  public employer-board index plus your own web finds) or **Full sweep** (~15–25 minutes, company discovery and
  up to 180–350 ATS boards). Combine this with profile selection if needed and wait for the answer.
- An explicit interactive Quick search or `gather` uses `ultron gather --profile <slug> --new-only --new-search`,
  then `ultron shortlist save`. If SearXNG is unavailable, ask before retrying with `--allow-fallback`.
  See `references/toolkit.md`.
- An Index search follows `references/index-first.md`: `ultron find --profile <slug>`, your own web search,
  then `ultron find --profile <slug> --top <lines> --keep <lines>` to save.
- `search planned [profile] [preset]` or an explicit full or deep search uses the Full sweep in SKILL.md.
  Preset defaults to `deep`. Use `balanced` or `fast` only for a shorter sweep the user asks for.
- `search quick [profile] [preset]` and explicit unattended requests use
  `ultron run --unattended --profile <slug> [--preset <p>]`. Summarize it as a heuristic-only run.
- After either interactive mode report results, coverage and available next steps in the user's language.
- `search watch [profile]`: `ultron watch --profile <slug>`; summarize the new postings per employer and the
  postings that closed, and offer a search to judge the new ones. `ultron watchlist list|add|remove --profile
  <slug>` shows or edits the watched boards (`references/toolkit.md`).
- `search saved ...`: `ultron saved-search list|run|create|delete`; see `references/scheduling.md`.

### profile

- `profile`: `ultron profile list`. If the list is empty, offer `profile cv <path>` or the bundled example
  (`ultron profile install-example`).
- `profile show <profile>`: `ultron profile show <slug>`; summarize roles, seniority, geography scope and languages.
- `profile cv <path>`: the CV-to-profile steps in `references/profile.md` (extract, draft, validate, show the user,
  save only after they confirm).
- `profile new`: the interview in `references/profile-interview.md`.
- `profile edit <profile> [what]`: "Refining a profile in conversation" in `references/profile.md`
  (`ultron profile edit <slug> ... --dry-run`, show the diff, apply after the user confirms).
- `profile undo <profile>`: `ultron profile undo <slug> --dry-run`, show the diff, then `ultron profile undo <slug>`.
- `profile companies [profile]`: `ultron seeds list --profile <slug>`; group by ATS vendor and show the count.

### salary

- `salary [cv|profile]`: follow `references/salary.md` (`ultron salary analyze` to inspect CV tenure
  and local run disclosures, web research on `research_queries`, then `ultron salary save --dry-run`
  and apply after user confirmation).

### cv

- `cv audit <path>` / `cv optimize <path>`: follow `references/cv-ats.md` (source audit with `--preview`, a
  grounded rewrite, and `ultron cv build-docx --strict --preview` to verify and render the result).

### cover-letter

- `cover-letter [job|profile]`: follow `references/cover-letter.md` (`ultron cover-letter prepare` for scoped
  requirement matches and posting context, then `ultron cover-letter build-docx --strict --preview`
  to verify and render the letter). Inspect templates only when the user asks about them.

### jobs

- `jobs [filter]`: `ultron jobs list` with the options that match the filter words: a state (`unreviewed`,
  `shortlisted`, `applied`, `interview`, `rejected`, `archived`) → `--state`; a profile → `--profile`; a number → `--limit`;
  `new` alone means the `jobs new` command below.
- `jobs new`: take the latest finished run before the most recent one from `ultron runs list` and run
  `ultron jobs new-since <run_id>`; with a single run, show `ultron jobs list --new`.
- `jobs mark <job> <state> [note]`: `<job>` is a URL, an identity key, or a number from the last list you showed.
  Run `ultron jobs mark <key> <state>` and, with a note, `ultron jobs note <key> "<note>"`. Accept the user's words
  for states (e.g., applied → `applied`, discard/skip → `rejected`, keep/save/interested → `shortlisted`). For "this result is
  wrong/good" use `ultron jobs feedback`; see `references/jobs-ledger.md`.
- `jobs why <url>`: `ultron diagnose <url>`; explain the stage that dropped it, as `references/diagnose.md` says.

### runs

- `runs`: `ultron runs list`; show date, profile, preset, stages done and kept count, newest first.
- `runs show <run>`: `ultron runs show <run_id>`; summarize settings and counts (it prints the full profile; do not
  repeat it).
- `runs excel [run]`: `ultron export xlsx --run <run_id>` (latest finished run by default); give the file path.
- `runs html [run]`: `ultron export html --run <run_id>` (latest finished run by default); give the file path.
- `ledger web`: `ultron export web [--port <n>] [--run <run_id>] [--profile <slug>] [--no-open] [--editable]`.
  Starts a loopback-only viewer and prints its URL in JSON. It runs in read-only mode by default.
  Add `--editable` when the user requests saving review states, notes, feedback, or watchlist changes.
  Paste the one-use private launch URL into the browser for an editable session.

### system

- `system`: `ultron doctor`; list failed checks with their `fix`.
- `system report [bug|issue]`: prepare a public GitHub issue using `references/issue-reporting.md`.
  Show the draft before submitting it.
- `system update [version]`: follow "Updating ULTRON" below.
- `system data [action]`: `ultron data <action>`, `status` by default; see `references/data-maintenance.md`.
  Destructive actions (`cleanup`, `delete-run`, `purge`, `restore`) always run as a preview first and only execute
  after the user confirms the preview.

## Updating ULTRON

`ultron update --check` compares the installed version with the latest stable GitHub release
(`installed`, `latest`, `update_available`, `release_url`) and never changes anything. Drafts and prereleases
are ignored; offline it returns the error `update_check_failed`.

To update, ask the user first. If they agree:

1. Run `ultron update` (or `ultron update --to vX.Y.Z` for a specific stable release; never `main`). Add
   `--project DIR` only for an older project installation outside the current folder (newer ones are recorded in
   `installs.json`). It downloads and verifies that release's source into a new temporary folder and returns
   `commands`: one `install.py --update` per installed scope that needs it (global and/or project, with their
   platforms). `reason` is `cli_outdated`, or `stale_skill_copies` when the CLI is current but some skill copies
   are older. It never runs them, because the running installation cannot replace itself.
2. If `status` is `up_to_date`, `no_release`, `no_installs` or `source_checkout`, tell the user (`detail`) and stop. With
   `dev_links`, those linked folders follow their git checkout and are not updated. `pruned_records` lists recorded
   folders that were deleted by hand; the next installer run drops them from `installs.json`. Tell the user about
   each `manual` entry (a copy that cannot be updated safely, for example next to a `--dev` link).
   If `downgrade` is true, the requested version is older than the installed one: confirm with the user again.
3. Otherwise run each entry of `commands` as its own separate process, one after another, exactly as given.
   `argv` is authoritative; `display` is the same command quoted for PowerShell on Windows and for sh elsewhere.
   Set the variables in `env` if present. Check that each installer prints `"ok": true`.
4. Run `ultron doctor` and report any failed check.
5. Tell the user to restart the agent session so the updated skill is loaded. The folder in `cleanup` may be
   deleted afterwards.


## Optional local web search

Docker is optional. Install the Python search extra to enable the ddgs provider.
Use these commands to manage a local SearXNG instance bound to IPv4 loopback:

- `ultron searxng up [--port 8888]` starts the service and checks its JSON API.
- `ultron searxng status` reports the current container and JSON API health.
- `ultron searxng restart [--port 8888]` restarts the managed service.
- `ultron searxng diagnose` returns health, Docker version and recent redacted logs.
- `ultron searxng down` removes the managed container and retains its local configuration.

## Gather candidates

`ultron gather --profile <slug>` discovers and inspects postings with keyless web search, watch, ATS boards
and feeds. It returns factual dossiers and caches them for `ultron shortlist save`. Use `--web-provider none`
to skip web search. If you need more matches, use `ultron gather --profile <slug> --more` in the same
search to review [additional local dossiers](toolkit.md#additional-local-dossiers) before fetching more pages.
After a web-enabled gather, `ultron gather --profile <slug> --follow-up "<phrase>"`
can collect more postings once in the same search. Supply up to `web_search.follow_up_capacity` phrases by
repeating `--follow-up` in that call. See [the toolkit guide](toolkit.md#optional-web-only-follow-up).
