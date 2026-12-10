"""Greenhouse job-board API client with US/EU endpoint fallback."""

from __future__ import annotations

import html
import logging
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from ultron.core.ats.clients.base import UNCHECKED_ERRORS, AtsHTTPClient, AtsPosting
from ultron.core.ats.vendors import greenhouse_job_url
from ultron.infra.http_errors import HttpError
from ultron.infra.net import URLRejected

logger = logging.getLogger(__name__)


def _canonical_greenhouse_url(board_identifier: str, job: dict, *, eu: bool = False) -> str:
    job_id = str(job.get("id") or "").strip()
    if job_id.isdigit():
        if eu:
            return f"https://boards.eu.greenhouse.io/{board_identifier}/jobs/{job_id}"
        return greenhouse_job_url(board_identifier, job_id)

    absolute_url = str(job.get("absolute_url") or "").strip()
    if absolute_url:
        parsed = urlparse(absolute_url)
        gh_jid = parse_qs(parsed.query).get("gh_jid", [""])[0].strip()
        if gh_jid.isdigit():
            if eu:
                return f"https://boards.eu.greenhouse.io/{board_identifier}/jobs/{gh_jid}"
            return greenhouse_job_url(board_identifier, gh_jid)

    return absolute_url


def fetch_greenhouse_jobs(
    board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient, include_content: bool = False,
) -> list[AtsPosting]:
    """Fetch open postings from a Greenhouse job board; ``include_content`` also returns each posting's text.

    A board whose listing with text fails (a large board can exceed the response size limit) is listed again
    without text, so its postings are never lost. An error status (a removed board's 404) is raised at once:
    the same request without text would get the same answer.
    """
    if include_content:
        try:
            return _fetch(board_identifier, timeout, client, include_content=True)
        except UNCHECKED_ERRORS:
            raise
        except Exception as exc:
            if _is_error_status(exc):
                raise
            logger.debug("greenhouse board %s: listing with text failed (%s), listing without it",
                         board_identifier, type(exc).__name__)
    return _fetch(board_identifier, timeout, client, include_content=False)


def _is_error_status(exc: Exception) -> bool:
    return isinstance(exc, HttpError) and (exc.status_code or 0) >= 300


def _regional_failure(failures: list[Exception]) -> Exception:
    """Pick the failure to raise when both regional endpoints failed.

    A transport or size failure on one region wins over an error status on the other: a US-only board whose
    listing with text is too large must not be reported as the EU endpoint's 404, which would skip the retry
    without text and drop the board.
    """
    return next((exc for exc in failures if not _is_error_status(exc)), failures[-1])


def _fetch(board_identifier: str, timeout: int, client: AtsHTTPClient, *, include_content: bool) -> list[AtsPosting]:
    fetch_json = client.request_json
    payload = None
    used_eu = False
    failures: list[Exception] = []
    for host, is_eu in (("boards-api.greenhouse.io", False), ("boards-api.eu.greenhouse.io", True)):
        url = f"https://{host}/v1/boards/{board_identifier}/jobs?content={'true' if include_content else 'false'}"
        try:
            payload = fetch_json(url, timeout=timeout)
            used_eu = is_eu
            break
        except UNCHECKED_ERRORS:
            raise
        except URLRejected:
            # A policy or DNS rejection of the EU fallback (its API host may not resolve) must not replace the
            # primary host's error: a board removed from Greenhouse would be reported as dns_resolution_failed.
            if is_eu and failures:
                break
            raise
        except Exception as exc:
            failures.append(exc)
            continue
    if payload is None:
        if failures:
            raise _regional_failure(failures)
        return []
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []

    output: list[AtsPosting] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("title") or "").strip()
        apply_url = _canonical_greenhouse_url(board_identifier, job, eu=used_eu)
        if not title or not apply_url:
            continue
        location = ""
        location_payload = job.get("location")
        if isinstance(location_payload, dict):
            location = str(location_payload.get("name") or "").strip()
        posted_at = str(job.get("first_published") or job.get("created_at") or job.get("updated_at") or "").strip() or None
        output.append(
            AtsPosting(
                title=title,
                apply_url=apply_url,
                location=location,
                posted_at=posted_at,
                raw_payload={key: value for key, value in job.items() if key != "content"},
                description=_content_text(job.get("content")),
                provider_job_key=_provider_job_key(job, eu=used_eu),
            )
        )
    return output


def _provider_job_key(job: dict, *, eu: bool) -> str:
    internal_id = job.get("internal_job_id")
    public_id = job.get("id")
    # Require a published posting ID so the client constructs the canonical vendor URL.
    if type(internal_id) is not int or internal_id <= 0 or type(public_id) is not int or public_id <= 0:
        return ""
    region = "eu" if eu else "us"
    return f"greenhouse:{region}:{internal_id}"


_LINE_BREAK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "footer", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "ol", "p", "section", "table", "td", "th", "tr", "ul",
})
_HIDDEN_TAGS = frozenset({"script", "style"})


class _PostingText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.line: list[str] = []
        self.hidden = False

    def _break_line(self) -> None:
        line = " ".join("".join(self.line).split())
        if line:
            self.lines.append(line)
        self.line.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Start a new block while leaving inline formatting inside the current line."""
        if tag in _HIDDEN_TAGS:
            self.hidden = True
        elif tag in _LINE_BREAK_TAGS:
            self._break_line()

    def handle_endtag(self, tag: str) -> None:
        """Close a text block or leave an invisible script or style block."""
        if tag in _HIDDEN_TAGS:
            self.hidden = False
        elif tag in _LINE_BREAK_TAGS:
            self._break_line()

    def handle_data(self, data: str) -> None:
        """Keep visible text and its spacing across adjacent inline elements."""
        if not self.hidden:
            self.line.append(data)

    def text(self) -> str:
        """Return the extracted content with one line per block."""
        self._break_line()
        return "\n".join(self.lines)


def _content_text(content: object) -> str:
    """Extract posting text without breaking salary and geography clauses at inline tags."""
    if not isinstance(content, str) or not content:
        return ""
    parser = _PostingText()
    parser.feed(html.unescape(content))
    parser.close()
    return parser.text()
