"""Lever postings API client with US/EU endpoint fallback."""

from __future__ import annotations

from datetime import UTC, datetime

from ultron.core.ats.clients.base import (
    UNCHECKED_ERRORS,
    AtsHTTPClient,
    AtsPosting,
    regional_failure,
    unique_listing_urls,
)
from ultron.core.extractors.text import html_to_text

_BARE_REMOTE = frozenset({"remote", "fully remote", "remote - anywhere", "remote position"})


def _with_us_country(location: str, country: object) -> str:
    """A bare "Remote" location of a posting Lever places in the US, as "Remote, United States".

    Lever's ``country`` is the country of the posting's location. In a sample of 25 bare-remote postings with
    ``country: US`` all were US jobs, so the country is stated; other codes are left out ("DE" also reads as a
    US state code).
    """
    if country == "US" and location.casefold() in _BARE_REMOTE:
        return f"{location}, United States"
    return location


def _iso_date(created_at: object) -> str | None:
    """Lever's ``createdAt`` (milliseconds since 1970) as an ISO date ("2026-11-30"), else ``None``."""
    try:
        return datetime.fromtimestamp(float(created_at) / 1000, UTC).date().isoformat() if created_at else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _lever_payload(
    board_identifier: str, timeout: int, client: AtsHTTPClient,
) -> tuple[list | None, list[Exception], str]:
    """``(jobs, failures, public board)`` of one board token: ``jobs`` is ``None`` when every host failed."""
    # EU-resident boards live on api.eu.lever.co; retry there when the
    # primary host errors or returns an empty list.
    jobs: list | None = None
    failures: list[Exception] = []
    for host in ("api.lever.co", "api.eu.lever.co"):
        url = f"https://{host}/v0/postings/{board_identifier}?mode=json"
        try:
            payload = client.request_json(url, timeout=timeout)
        except UNCHECKED_ERRORS:
            raise
        except Exception as exc:
            failures.append(exc)
            continue
        jobs = payload if isinstance(payload, list) else []
        if jobs:
            board = f"https://{host.replace('api.', 'jobs.', 1)}/{board_identifier}"
            return jobs, failures, board
    return jobs, failures, ""


def fetch_lever_jobs(board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient) -> list[AtsPosting]:
    """Fetch open postings from a Lever board.

    Lever matches board tokens case-sensitively ("Osmind" lists a board that "osmind" does not find). A token with
    upper-case letters that finds nothing on either host is tried once more in lower case, the form most boards use.
    """
    jobs, failures, board = _lever_payload(board_identifier, timeout, client)
    if not jobs and board_identifier != board_identifier.lower():
        lower_jobs, lower_failures, lower_board = _lever_payload(board_identifier.lower(), timeout, client)
        if lower_jobs or jobs is None:
            jobs, failures, board = lower_jobs, failures + lower_failures, lower_board
    if jobs is None:
        # Transport failure on every host is an error; a board that simply had
        # no postings (jobs == []) falls through and returns an empty list.
        if failures:
            raise regional_failure(failures)
        return []

    unique = unique_listing_urls(jobs, "hostedUrl")
    output: list[AtsPosting] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("text") or "").strip()
        apply_url = str(job.get("hostedUrl") or "").strip()
        if not title or not apply_url:
            continue
        categories = job.get("categories") if isinstance(job.get("categories"), dict) else {}
        locations = [str(categories.get("location") or "").strip()]
        all_locations = categories.get("allLocations")
        if isinstance(all_locations, list):
            locations.extend(item.strip() for item in all_locations if isinstance(item, str))
        locations = [_with_us_country(item, job.get("country")) for item in locations]
        posted_at = _iso_date(job.get("createdAt"))
        output.append(
            AtsPosting(
                title=title,
                apply_url=apply_url,
                location="; ".join(dict.fromkeys(filter(None, locations))),
                remote_hint=str(job.get("workplaceType") or "").strip(),
                posted_at=posted_at,
                raw_payload=job,
                description=_lever_text(job),
                listing_board=board if apply_url in unique else "",
            )
        )
    return output


def _lever_text(job: dict) -> str:
    """The plain text of a Lever posting: its description and its lists (requirements, responsibilities)."""
    parts = [str(job.get("descriptionPlain") or "")]
    sections = job.get("lists")
    for item in sections if isinstance(sections, list) else ():
        if isinstance(item, dict):
            parts.append(str(item.get("text") or ""))
            parts.append(html_to_text(str(item.get("content") or "")))
    parts.append(str(job.get("additionalPlain") or ""))
    # One line per paragraph: geography excerpts pick lines, so a restriction late in the text stays visible.
    lines = (" ".join(line.split()) for part in parts for line in part.splitlines())
    return "\n".join(line for line in lines if line)
