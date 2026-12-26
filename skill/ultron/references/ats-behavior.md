# How job boards behave

Employers publish through applicant tracking systems (ATS), and each one answers in its own way. These are fixed traits of the
vendor, not faults of a search: plan for them, do not retry against them and do not discard a posting because of them.
The counts are postings read out of postings tried in three live searches (December 2026).

| Vendor (host) | What happens | What to do |
|---|---|---|
| Ashby, Greenhouse, Lever, Personio, Recruitee, Teamtailor, BambooHR, Jobvite | Read reliably (all 308 of 308) | Trust `open` and `closed`. `ultron find` reads their whole board in one request, so new postings show up too |
| Eightfold, SAP SuccessFactors and employers' own career sites | Usually read | Trust `open` and `closed` |
| **Workday** (`*.myworkdayjobs.com`) | **Always limits requests**: all employers share one limit, and after about ten requests it answers HTTP 429 for a minute or more (27 of 82) | Expect most to stay unread. Judge by title, employer and place. Never open many in a row or retry at once; use the few reads on the postings you doubt |
| Workable (`apply.workable.com`) | Limits requests in the same way and often returns a page without text (0 of 24) | `ultron find` asks its board instead: `open on the employer's board` means it is listed right now |
| Oracle (`*.oraclecloud.com`), Cornerstone (`*.csod.com`), Zoho Recruit (`*.zohorecruit.*`), ADP, Dayforce, UKG | The page is built by a script, so a plain request finds no text (1 of 79 for the first three) | Do not open them again with a plain request. `ultron index` has the text of most of them, except Zoho |

- **Unread is not closed.** `VendorBlocked`, `js_shell` or `page not read` say nothing about the vacancy. A posting from the map was
  open when the map was made, at most a week ago: keep it if its columns fit and tell the user that its page could not be checked.
- **Closed is a clear answer:** HTTP 404 or 410, an expired date or a notice on the page.
- **A limit belongs to the vendor, not to the employer.** Another Workday employer meets the same limit. Go on with other
  vendors and return after a few minutes if a posting matters. Do not try to get around a limit.
- **One posting, several addresses.** Workday and SuccessFactors serve the same vacancy per language or site: count it once.
