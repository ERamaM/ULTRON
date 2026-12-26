"""Which vendors' posting pages a plain request cannot read, and why (``references/ats-behavior.md``)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_BROWSER_ONLY = re.compile(r"(?:^|\.)(?:oraclecloud\.com|csod\.com|zohorecruit\.[a-z.]{2,6})$")
_RATE_LIMITED = {"myworkdayjobs.com": "Workday", "workable.com": "Workable"}

# Their pages answer few requests and seldom carry the text, so a posting its board lists is not opened again.
RATE_LIMITED_PAGES = frozenset({"workable"})


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def needs_browser(url: str) -> bool:
    """Whether the page of ``url`` is built by a script, so a plain request finds no posting text."""
    return _BROWSER_ONLY.search(_host(url)) is not None


def unread_reason(url: str) -> str:
    """Why the page of ``url`` was not read, in a few words for the agent."""
    if needs_browser(url):
        return "page not read (needs a browser)"
    vendor = _RATE_LIMITED.get(".".join(_host(url).split(".")[-2:]))
    return f"page not read ({vendor} limits requests)" if vendor else "page not read"
