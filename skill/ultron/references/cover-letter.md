# Tailored Cover Letter Workflow (`ultron cover-letter`)

Use `--preview` when building and pass `--page-size a4` or `--page-size letter` for bundled
templates so the letter matches the CV. A custom template controls its own page size.
Open every PNG in `preview.images` with vision. Check for one balanced page, clean margins,
legible text, and spillover. Rebuild with `--strict --preview` when text changes so the same
verification and visual checks apply. If images are unavailable, report that visual review was skipped, explain
the local tool hint in `warnings`, and still deliver the DOCX.

Check `pages` and `page_count_source` (in `layout` for cover letters) after generating a DOCX. `pdf_render` means the count was verified against a temporary local PDF rendered with LibreOffice or Microsoft Word. Otherwise, ULTRON uses saved Word pagination or marks the count as `estimated`. Flag letters that exceed one page and use the source when describing an estimate.

ULTRON drafts tailored, truthful cover letters from a verified CV and a target job or search profile, verifies every claim against the source CV, and exports clean Word (`.docx`) files.

## 1. Choose a template (or inspect placeholders)

Choose a bundled ATS-safe single-column Word template based on the desired style:

- `classic`: Georgia serif letterhead with crisp divider rule and traditional business-letter cadence.
- `modern`: Calibri contemporary layout with a deep-navy accent border on the subject block.
- `executive`: Cambria full-width dark-slate shaded header banner with balanced executive spacing.

Use `ultron cover-letter templates` when the user asks about template options or custom placeholders.
To export editable starters with `{{placeholder}}` tags:

```sh
ultron cover-letter templates --export <dir> [--template classic|modern|executive] [--force]
```

Supported custom placeholders: `{{candidate_name}}`, `{{candidate_email}}`, `{{candidate_phone}}`, `{{candidate_location}}`, `{{candidate_links}}`, `{{date}}`, `{{recipient_name}}`, `{{recipient_title}}`, `{{company}}`, `{{role}}`, `{{subject}}`, `{{salutation}}`, `{{opening}}`, `{{paragraphs}}`, `{{highlights}}`, `{{closing}}`, `{{signoff}}`, `{{body}}`. Multiline placeholders (`{{body}}`, `{{paragraphs}}`, `{{highlights}}`) expand cleanly across styled paragraphs when placed on their own line.

## 2. Prepare the evidence brief

Pair the candidate's CV with a job posting (`--job` from a run/ledger or URL, or `--job-file`) or a saved `--profile` (which auto-loads `source_cv` when `--cv` is omitted):

```sh
ultron cover-letter prepare [--cv <cv_path>] [--profile <slug>] [--job <key_or_url> | --job-file <path>] [--run <run_id>] [--lang <code>] [--tone formal|direct|warm] [--as-of YYYY-MM-DD]
```

Language is auto-detected from the job posting (`en`, `es`, `de`, `fr`, `pt`, `it`) and can be overridden with `--lang`. The default tone is `direct`.

## 3. Draft strictly from verified facts

Use the prepared evidence and facts the user explicitly confirms.

- Open with the specific product or team problem in `posting_context.company_and_team`. Connect
  each relevant `requirement_matches` pair to a concrete method, decision, or trade-off from
  its source role. Keep tools, dates, metrics, and outcomes attributed to that same employer.
- Fold `posting_context.work_mode_and_location` into the narrative when both the posting and
  candidate evidence support the fit. Confirm uncertain residence eligibility or work arrangements
  with the user before claiming compatibility.
- Use connected paragraphs in the resolved language and tone. Use highlights when the user wants
  bullets or when listing distinct verified metrics makes the evidence clearer. For a requirement
  whose proof is missing, omit the claim or ask the user to confirm it for `--confirmed`.

Drafts may be YAML-frontmatter Markdown (`.md`) or JSON (`.json`):

```json
{
  "candidate_name": "Ada Lovelace",
  "candidate_email": "ada@example.com",
  "date": "2026-11-21",
  "company": "Acme Corp",
  "role": "Senior Python Engineer",
  "subject": "Application: Senior Python Engineer",
  "salutation": "Dear Hiring Team,",
  "opening": "...",
  "paragraphs": ["..."],
  "closing": "...",
  "signoff": "Best regards,",
  "language": "en",
  "tone": "direct"
}
```

## 4. Verify truthfulness and export `.docx`

Build, verify and preview the document in one call.

```sh
ultron cover-letter build-docx --from <draft_path> --source-cv <cv_path> --page-size <a4|letter> --strict --preview [--out <out.docx>] [--out-md <out.md>] [--template classic|modern|executive] [--confirmed <path>]
```

For a custom `.docx` template pass `--template-file <custom.docx>` and use its page size. If strict
verification reports a claim issue, revise the draft or ask the user to confirm that fact. Use
`ultron cover-letter verify-truth --source-cv <cv_path> --draft <draft_path> --strict` when diagnosing
that failure without rendering.
