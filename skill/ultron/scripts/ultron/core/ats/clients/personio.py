"""Personio job-board client: the XML feed, or the careers page's ``search.json``."""

from __future__ import annotations

from defusedxml import ElementTree as ET

from ultron.core.ats.clients.base import (
    UNCHECKED_ERRORS,
    AtsClientError,
    AtsHTTPClient,
    AtsPosting,
    locator_has_host,
    locator_url,
)


def _looks_like_personio_xml(payload: str) -> bool:
    normalized = payload.lstrip().lower()
    if not normalized:
        return False
    return normalized.startswith("<?xml") or "<workzag-jobs" in normalized or "<position" in normalized


def _hosts(board_identifier: str) -> list[str]:
    hosts = [f"{board_identifier}.jobs.personio.de", f"{board_identifier}.jobs.personio.com"]
    if locator_has_host(board_identifier):
        # Only a host-like locator is tried as is: a bare slug ("https://acme/xml") is always rejected, and that
        # rejection would replace the real reason (e.g. a 404 for a removed board) as the reported error.
        hosts.append(board_identifier)
    return hosts


def _xml_feed(hosts: list[str], timeout: int, client: AtsHTTPClient):
    """``(root, host, error)``: the first host whose ``/xml`` feed parses, else ``None`` and the last error."""
    last_exc: Exception | None = None
    for host in hosts:
        url = locator_url(host, "xml")
        try:
            payload = client.request_text(url, timeout=timeout)
        except UNCHECKED_ERRORS:
            raise
        except Exception as exc:
            last_exc = exc
            continue
        if not payload:
            continue
        if not _looks_like_personio_xml(payload):
            last_exc = AtsClientError(f"personio_invalid_payload={url}")
            continue
        try:
            return ET.fromstring(payload), host, None
        except (ET.ParseError, ValueError) as exc:  # ValueError: defusedxml forbids DTD/entities
            last_exc = exc
    return None, "", last_exc


def _search_json(hosts: list[str], timeout: int, client: AtsHTTPClient) -> tuple[list[dict], str] | None:
    """``(jobs, host)`` from the careers page's ``search.json``, which some accounts serve without ``/xml``."""
    for host in hosts:
        try:
            payload = client.request_json(locator_url(host, "search.json"), timeout=timeout)
        except UNCHECKED_ERRORS:
            raise
        except Exception:  # the /xml error is the one reported when no host answers
            payload = None
        if isinstance(payload, list):
            return [job for job in payload if isinstance(job, dict)], host
    return None


def _search_postings(jobs: list[dict], host: str) -> list[AtsPosting]:
    out = []
    for job in jobs:
        title, job_id = str(job.get("name") or "").strip(), str(job.get("id") or "").strip()
        if title and job_id.isdigit():
            out.append(AtsPosting(title=title, apply_url=locator_url(host, "job", job_id),
                                  location=str(job.get("office") or "").strip()))
    return out


def fetch_personio_jobs(
    board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient
) -> list[AtsPosting]:
    """Fetch open postings from a Personio board: its ``/xml`` feed, else its careers page's ``search.json``."""
    hosts = _hosts(board_identifier)
    root, feed_host, last_exc = _xml_feed(hosts, timeout, client)
    if root is None:
        if last_exc is None:
            return []  # an empty feed is just no jobs
        # Some accounts answer 404 on /xml while their careers page lists jobs (hakuna, issue #176).
        found = _search_json(hosts, timeout, client)
        if found is None:
            raise AtsClientError(str(last_exc))
        return _search_postings(*found)

    # The Personio XML feed has no <url>/<jobUrl> element, so fall back to the
    # board's public job page (https://{slug}.jobs.personio.de/job/{id}).
    out: list[AtsPosting] = []
    for job in root.findall(".//position"):
        title = (job.findtext("name") or "").strip()
        career_url = (job.findtext("url") or job.findtext("jobUrl") or "").strip()
        if not career_url:
            job_id = (job.findtext("id") or "").strip()
            if job_id:
                career_url = locator_url(feed_host, "job", job_id)
        location = (job.findtext("office") or job.findtext("location") or "").strip()
        posted_at = (job.findtext("createdAt") or job.findtext("date") or "").strip() or None
        if title and career_url:
            out.append(AtsPosting(title=title, apply_url=career_url, location=location, posted_at=posted_at))
    return out
