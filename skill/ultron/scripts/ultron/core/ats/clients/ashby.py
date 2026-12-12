"""Ashby public job-board API client."""

from __future__ import annotations

from ultron.core.ats.clients.base import AtsClientError, AtsHTTPClient, AtsPosting, unique_listing_urls

ASHBY_API_HOST = "api.ashbyhq.com"


def fetch_ashby_jobs(board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient) -> list[AtsPosting]:
    """Fetch open postings from an Ashby hosted job board."""
    url = f"https://{ASHBY_API_HOST}/posting-api/job-board/{board_identifier}"
    payload = client.request_json(url, timeout=timeout)
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise AtsClientError("unexpected_payload")

    unique = unique_listing_urls(jobs, "jobUrl")
    output: list[AtsPosting] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("title") or "").strip()
        job_url = str(job.get("jobUrl") or "").strip()
        if not title or not job_url or not job.get("isListed", True) or job.get("isArchived") is True:
            continue
        locations = [str(job.get("location") or "").strip()]
        secondary_locations = job.get("secondaryLocations")
        if isinstance(secondary_locations, list):
            locations.extend(
                str(item.get("location") or "").strip() for item in secondary_locations if isinstance(item, dict)
            )
        description = job.get("descriptionPlain")
        output.append(AtsPosting(
            title=title,
            apply_url=job_url,
            location="; ".join(dict.fromkeys(filter(None, locations))),
            remote_hint=str(job.get("workplaceType") or "").strip(),
            posted_at=str(job.get("publishedAt") or "").strip() or None,
            raw_payload={key: value for key, value in job.items() if key not in {"descriptionHtml", "descriptionPlain"}},
            description=description.strip() if isinstance(description, str) else "",
            listing_board=f"https://jobs.ashbyhq.com/{board_identifier}" if job_url in unique else "",
        ))
    return output
