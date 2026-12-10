"""Workable public widget API client."""

from __future__ import annotations

from ultron.core.ats.clients.base import AtsHTTPClient, AtsPosting, location_text
from ultron.infra.http_errors import HttpError


def _location_values(locations: list, *, hidden: bool) -> list[str]:
    return list(dict.fromkeys(
        value for item in locations
        if isinstance(item, dict) and (item.get("hidden") is True) is hidden
        if (value := location_text(item))
    ))


def workable_locations(job: dict) -> list[str]:
    """Read the locations of a board or detail response: the public ones, else the hidden ones.

    A posting whose every location is hidden shows only "Remote" on its page, yet the hidden locations are where it
    hires. Campaign C19: a remote posting open only in the Philippines, India, Honduras, Colombia and Mexico (all
    hidden) reached a European shortlist with no location at all.
    """
    locations = job.get("locations")
    if isinstance(locations, list) and locations:
        return _location_values(locations, hidden=False) or _location_values(locations, hidden=True)
    fallback = location_text(job.get("location")) or location_text({
        key: job.get(key) for key in ("city", "state", "country")
    })
    return [fallback] if fallback else []


def fetch_workable_jobs(
    board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient
) -> list[AtsPosting]:
    """Fetch open postings from a Workable hosted board."""
    # Public widget API used by Workable hosted boards.
    url = f"https://apply.workable.com/api/v1/widget/accounts/{board_identifier}"
    try:
        payload = client.request_json(f"{url}?details=true", timeout=timeout)
    except HttpError as exc:
        # A large board's detailed listing (descriptions included) outgrows the response size cap and arrives cut
        # off (campaign C18: 5.5 MB for 618 jobs). The listing without details has the same fields but the
        # descriptions, at a fraction of the size; fetch reads each posting page later anyway.
        if exc.status_code != 200:
            raise
        payload = client.request_json(url, timeout=timeout)
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []

    postings: dict[str, AtsPosting] = {}
    # Per posting URL: its public locations and its hidden ones, each in first-seen order.
    locations_by_url: dict[str, tuple[dict[str, None], dict[str, None]]] = {}
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("title") or "").strip()
        apply_url = str(job.get("url") or "").strip()
        if not title or not apply_url:
            continue
        # The widget repeats the same URL once per location; hidden ones count only if the posting has no public one.
        public, hidden = locations_by_url.setdefault(apply_url, ({}, {}))
        locations = job.get("locations")
        if isinstance(locations, list) and locations:
            public.update(dict.fromkeys(_location_values(locations, hidden=False)))
            hidden.update(dict.fromkeys(_location_values(locations, hidden=True)))
        else:
            public.update(dict.fromkeys(workable_locations(job)))  # the row's own location fields
        if apply_url not in postings:
            postings[apply_url] = AtsPosting(
                title=title,
                apply_url=apply_url,
                remote_hint="Remote" if job.get("telecommuting") is True else "",
                posted_at=str(job.get("published_on") or job.get("published") or job.get("created_at") or "").strip() or None,
                raw_payload=job,
            )
    for url, posting in postings.items():
        public, hidden = locations_by_url[url]
        posting.location = "; ".join(public or hidden)
    return list(postings.values())
