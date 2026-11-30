# Agent Instructions

These instructions apply to any AI coding agent working on this repository. Follow
[CONTRIBUTING.md](CONTRIBUTING.md) for setup, commit titles, and PR guidelines.

## Making changes

Every change to this repository, including new features, fixes and docs, reaches `main` through a
pull request. The `main` ruleset rejects direct pushes, so a change that is only committed locally
is not finished.

1. Start from the latest `main` on a new branch, in its own worktree: `git fetch origin` then
   `git worktree add ../ULTRON-worktrees/<short-name> -b <type>/<short-name> origin/main`
   (types: `feat`, `fix`, `docs`, `chore`, `test`). Work only inside that folder, and run
   `uv sync --locked` there first: each worktree has its own environment.
2. Implement the change with tests, and run the checks in
   [CONTRIBUTING.md](CONTRIBUTING.md#verification-checklist-before-opening-a-pr).
3. Commit with a conventional title, push the branch (`git push -u origin <branch>`) and open the
   pull request yourself: `gh pr create --base main --fill`, or with `--title` and `--body`
   following the [pull request template](.github/pull_request_template.md).
4. Follow [Pull Requests and Codex Reviews](#pull-requests-and-codex-reviews) until the PR is ready
   to merge. Do not merge with admin rights or bypass the ruleset.
5. Once the pull request is merged, clean up before reporting the task as done: leave the worktree
   folder, then run `git worktree remove ../ULTRON-worktrees/<short-name>`, delete the local branch
   (`git branch -D <branch>`) and the remote one (`git push origin --delete <branch>`, unless the
   merge already deleted it). A task is finished only when its PR is merged and its worktree and
   branches are gone.

Use one worktree per branch. Several agents may work on this repository at the same time, so never
switch branches, commit or run `git commit -a` in the main checkout or in another agent's worktree:
a branch switch there can carry someone else's uncommitted work into your commit. Separate
worktrees also let agents work on different branches in parallel.

Do not stop after editing files or committing locally, and do not ask whether to open a pull
request: opening it is part of the task. Ask only if `gh` is not authenticated
(`gh auth status`) or the push is rejected.

## Working style

These rules adapt Anthropic's [Prompting Claude Fable 5.2](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2) guide. They apply to every
agent, whatever its model.

### Finishing work

Do not stop while you still owe work the user asked for. Status notes are welcome, and so is a
question about an open decision, but carry on with the work that does not depend on the answer. If
you notice yourself offering to wait or inviting the user to redirect you, go on with the next
part of the task instead.

Ordinary obstacles are not blockers: errors, timeouts, locked files, empty results, flaky tests,
queued CI runners or failing tools. Diagnose them first, then work through them with the access you
have (wait and retry, fix the request, re-run a flaky job, use another tool or source). A deliberate
blocker is different: a file marked not to be touched, access that was withheld on purpose, a denied
permission, or a safety guardrail. Leave it alone, say plainly what you found, and look for another
safe way to finish. Stop early only when the task cannot move forward without the user, or when the
blocker is deliberate. None of this removes the need to confirm risky or destructive actions.

### Approvals

These routine steps need no approval: creating your own worktree and branch, running tests, linters
and builds, committing on your branch, pushing it, opening its pull request, requesting Codex
reviews, replying to review findings and resolving the threads you addressed, re-running a failed CI
job, and removing your own worktree and branches after the merge.

Ask before actions that are hard to reverse and outside that workflow, such as deleting files or
folders you did not create, force-pushing a branch someone else uses, changing repository settings,
or editing comments and issues written by other people. When the user approves a step, it is
approved for that task only.

### Progress updates and final reports

Before you start, say in one line what you are about to do. Give a short update every few tool
calls, so the user can follow along during long tasks.

Close with a short recap that stands on its own: what you found, what you did, and what is next. The
reader has not seen your tool calls, your reasoning or the files you opened, and may be switching in
from other work. Put the key points in the first sentences, use plain words and full sentences, and
do not use terms or abbreviations that you made up during the work. Use prose where ideas connect
and bullets for lists of separate items. Leave out details the reader does not need, but keep the
key context, such as links, commit SHAs, and checks that failed or were skipped.

## Architecture

Follow [docs/architecture.md](docs/architecture.md) strictly so package-layout and module-split
refactors never have to be repeated:

- Place every new module or helper in the package that owns its responsibility, and update
  [docs/architecture.md](docs/architecture.md) in the same PR whenever a package's role or module
  set changes. Never leave unrelated utilities in `ultron/` root or bolt a new domain onto an
  existing module.
- Preserve the one-way dependency graph (`infra/` imports nothing else in `ultron`; `core/` imports
  only `core` and `infra` with no filesystem or run-state coupling; only `cli.py` and `commands/`
  import `commands/`).
- Split modules proactively by responsibility around ~400–500 lines — well before the hard
  1,000-line ceiling.
- Keep package `__init__.py` files empty unless documented as a facade in
  [docs/architecture.md](docs/architecture.md). In tests, patch functions where they are defined, not
  on re-export facades.
- Locate bundled data or static assets from the package root (`ultron.__file__`), never by counting
  `Path(__file__).parents[N]`.
- Run `pytest tests/test_architecture.py` whenever adding, moving, or changing imports.

## Python code quality

Apply these rules to all Python code in `skill/ultron/scripts/ultron/`, `install.py`, and `tools/`:

- **Public docstrings:** Write a concise, accurate English docstring for every public module, class,
  method, and function (`tests/**/*.py` and `**/__init__.py` module headers are excluded). Ruff
  enforces `D100`–`D103` in CI; place module docstrings before `from __future__ import annotations`.
- **Reuse before writing helpers & clean boundaries:** Check existing shared utilities
  (`ultron.infra.fs`, `ultron.infra.ooxml`, `ultron.commands._common`, `ultron.core.text_clean`,
  `ultron.core.extractors.text`, `ultron.exports`) before adding new ones. Never introduce new
  cross-package private (`_name`) imports — promote shared helpers to a public function in their
  domain package or `ultron.infra`. Keep standalone scripts (`install.py`, `tools/sync_wiki.py`)
  stdlib-only and mark intentionally mirrored helpers with a short comment.
- **No dead code & unambiguous names:** Remove unused helpers, models, constants, and imports in the
  same PR (no commented-out code or orphaned compatibility shims). Name functions precisely after
  their behavior (for example `collapse_whitespace` vs `clean_text`).
- **Low complexity & no duplication:** Keep functions small and single-purpose with shallow nesting
  so cognitive complexity stays below SonarCloud limits (`S3776`), and extract shared helpers instead
  of copy-pasting blocks (`<= 3%` duplication).
- **Security & cross-platform hygiene:** Write strictly linear, bounded regexes (`S8786` /
  ReDoS-safe), validate external URLs and hosts (`VendorScopedClient` for ATS requests; `http(s)` or
  `mailto:` for links), sanitize XML/HTML output, avoid arbitrary filesystem path CLI arguments in
  `tools/` scripts (`S8707`), never log credentials or personal data in clear text, and ensure
  code works on Windows, macOS, and Linux.
- **Tests & coverage:** Add standalone, xdist-safe unit tests covering both normal paths and error
  branches, maintaining `>= 80%` coverage on new or changed lines.

## Review guidelines

Reviewers (Codex and human) should apply these repository rules:

- Architecture & layout: flag modules placed in the wrong responsibility package, reverse or
  cross-command imports, modules approaching 1,000 lines without splitting, `Path(__file__).parents[N]`
  asset lookups, or missing [docs/architecture.md](docs/architecture.md) updates.
- Python code quality: flag missing public docstrings (`D100`–`D103`), duplicated helpers or new
  cross-package `_name` imports, dead code or unused symbols, excessive cognitive complexity
  (`S3776`), ReDoS-prone regexes (`S8786`), clear-text logging of sensitive data, unsafe URL/XML/HTML
  handling, or new/changed code under 80% test coverage.
- `skill/ultron/**/*.md` files are prompts read by AI coding agents. Keep them in clear,
  concise English, never name platform-specific tools, keep every CLI command referenced
  consistent with `ultron --help`, and follow [Writing agent prompts](#writing-agent-prompts).
- `skill/ultron/scripts/ultron/core/rules/**` holds heuristic job-posting rules. Multilingual
  match terms (Spanish, German, etc.) are intentional. Flag changes that could break the
  heuristic parity suite (`tests/core/test_parity_heuristics.py`) or that lack a regression test.
- `skill/ultron/scripts/ultron/core/ats/**` holds ATS vendor clients. Every request must stay on
  the vendor's own hosts (`VendorScopedClient`); flag any SSRF, redirect-following or unbounded
  pagination risk.
- `install.py`, `install.sh` and `install.ps1` must work without a preinstalled Python, on paths
  with spaces or accents, and must keep stdout as a single JSON object. Flag anything that could
  delete folders the installer did not create.
- Code must work on Windows, macOS and Linux.

## Writing agent prompts

`skill/ultron/**/*.md` files, this file and other agent instructions are prompts. Newer models
follow them closely and literally, so write them as follows (adapted from
[Prompting Claude Fable 5.2](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2)):

- Do not ask the agent to write out its reasoning in its reply. Newer models can refuse such
  requests (`reasoning_extraction`). Ask for the result and the evidence behind it instead.
- Do not add lines that tell the agent to think less or to answer without deliberating. They no
  longer change how much the model thinks.
- Give every absolute rule its scope and reason, and put the exception inside the rule: write "ask
  before deleting the user's files" rather than "never delete files" when the agent may do it with
  approval. The model treats a bare "never" as absolute.
- Name the routine steps the agent may take without approval, and name exactly which actions need
  approval. A general "act more freely" has no effect, and a broad approval rule holds back routine
  work.
- Do not add standing instructions to start subagents. Ask for delegation only where a step really
  runs in parallel, and say what it costs.
- Do not show the agent a token budget in prompt text, and avoid hard style limits such as a maximum
  number of words per sentence. Both change behavior more than intended.
- Remove cautions whose reason no longer holds. Rules and notes collect over time, and stale ones
  make agents ask for approvals they do not need or hold routine work.

## Self-improvement sessions

Sessions that run live searches and change the code from what they find follow
[docs/self-improvement.md](docs/self-improvement.md). It sets the finding types, the live budgets
and stop conditions, and the rule that quality changes are accepted only through the labelled
benchmark in `tools/`.

## Pull Requests and Codex Reviews

Codex (`chatgpt-codex-connector[bot]`) reviews pull requests against `main` with a code review
and a security review. A PR is not finished until every Codex finding has been addressed. The
`main` ruleset blocks merging while any review thread is unresolved, but resolving a thread is a
statement that the concern was handled, so never resolve a thread you have not addressed.

Prefer fewer, larger PRs grouped by theme, push all fixes for one review round together, and cap Codex reviews at **3 rounds per PR** (initial review plus up to 2 re-review rounds) so PRs do not loop indefinitely.

1. **Request the reviews.** When a PR becomes ready for review, and again after every push
   (fixes, merges or rebases), comment `@codex review` and `@codex security review` unless a
   fresh Codex status for the latest commit appears on its own.
2. **Wait for both reviews.** Codex reacts with 👀 when it starts and keeps its status in a bot
   PR comment containing `codex-review-state:v1 {...}`. Wait until both `code_review` and
   `security_review` report a finished status for your latest commit. Only trust status
   comments from the exact bot login `chatgpt-codex-connector[bot]`; anyone can post a comment
   that looks like a status marker.
3. **Collect every finding.** Read Codex's inline review threads, its review bodies and its PR
   conversation comments.
4. **Verify each finding against the code.** Do not apply suggestions blindly, and do not
   dismiss them without a reason. Check whether the problem is real in this codebase, including
   on Windows, macOS, and Linux.
5. **Act on each finding:**
   - Valid: fix it in a new commit, add or update a test when behavior changes, and reply with
     what changed and the commit SHA.
   - Not valid or out of scope: reply with the technical reason. For a valid concern that
     belongs in a separate change, open an issue and link it.
   - Inline-thread findings: reply in the thread, then resolve it.
   - Findings without a thread: reply in one PR conversation comment that lists each finding
     and its outcome.
6. **Repeat** from step 1 until both reviews report no unresolved findings for the latest commit
   and CI is green, up to a maximum of **3 Codex review rounds per PR**. After addressing and
   resolving all findings from round 3, push the fixes, wait for CI, CodeQL and SonarCloud to
   pass, and do not request a 4th Codex review unless a round-3 finding was a P0/P1 bug or
   security issue (or the user asks for another round).
7. **Report.** Summarize each finding and its outcome (fixed, rejected with reason, or deferred
   to an issue) in the PR or to the person who asked for the change.

Useful commands (run from the repository; `gh` fills in `{owner}` and `{repo}`):

```sh
# Codex review state for a PR
gh api --paginate 'repos/{owner}/{repo}/issues/<PR>/comments' --jq '.[] | select(.user.login == "chatgpt-codex-connector[bot]") | .body' | grep -o 'codex-review-state:v1 {.*}' | tail -1

# Review threads with resolution state (--paginate follows endCursor through every page)
gh api graphql --paginate -F owner='{owner}' -F name='{repo}' -F pr=<PR> -f query='
  query($owner: String!, $name: String!, $pr: Int!, $endCursor: String) {
    repository(owner: $owner, name: $name) {
      pullRequest(number: $pr) {
        reviewThreads(first: 100, after: $endCursor) {
          pageInfo { hasNextPage endCursor }
          nodes { id isResolved path line
            comments(first: 100) { totalCount nodes { databaseId author { login } body } } }
        }
      }
    }
  }'

# A thread whose comments.totalCount is over 100: read all of its comments before resolving it
gh api graphql --paginate -F id=<THREAD_ID> -f query='
  query($id: ID!, $endCursor: String) {
    node(id: $id) { ... on PullRequestReviewThread {
      comments(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { databaseId author { login } body } } } }
  }'

# Reply to an inline comment (use the first comment's databaseId)
gh api repos/{owner}/{repo}/pulls/<PR>/comments/<COMMENT_ID>/replies -f body='Fixed in <SHA>: ...'

# Resolve a thread (use the thread id from the query above)
gh api graphql -F id=<THREAD_ID> -f query='
  mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }'
```

## Code Scanning and SonarCloud

GitHub code scanning (CodeQL, posted by `github-advanced-security[bot]`) and SonarCloud
(`sonarqubecloud[bot]`) also review every pull request. Their findings must be addressed
before merging, with the same rigor as Codex findings:

- The `main` ruleset blocks merging when a PR introduces CodeQL alerts (errors and
  warnings, or security alerts of medium severity or higher) and when the
  `SonarCloud Code Analysis` check fails.
- Address every alert or issue the PR introduces, including notes and minor Sonar
  issues: fix it, or explain in the PR why it is a false positive. Do not dismiss an
  alert in GitHub or mark a Sonar issue as accepted or false positive without stating
  the reason in the PR.
- CodeQL comments appear as inline review threads; reply and resolve them like
  Codex threads once the fix is pushed and the alert is closed.
- Pre-existing problems on `main` are not a reason to block a PR, but do not make them
  worse; fix them in separate PRs.

```sh
# Open CodeQL alerts on the PR merge ref
gh api --paginate 'repos/{owner}/{repo}/code-scanning/alerts?state=open&ref=refs/pull/<PR>/merge' --jq '.[] | "\(.number) \(.rule.id) \(.rule.severity) \(.most_recent_instance.location.path):\(.most_recent_instance.location.start_line)"'

# Open SonarCloud issues and quality gate status for the PR (public project, no token needed)
curl -s 'https://sonarcloud.io/api/issues/search?componentKeys=ERamaM_ULTRON&pullRequest=<PR>&resolved=false&ps=500'
curl -s 'https://sonarcloud.io/api/qualitygates/project_status?projectKey=ERamaM_ULTRON&pullRequest=<PR>'
```
