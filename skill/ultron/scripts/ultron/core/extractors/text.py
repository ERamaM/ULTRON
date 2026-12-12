"""Text helpers shared by the page extractors: HTML to text, whitespace, remote-work hints and joins."""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Iterable
from itertools import chain

from bs4 import BeautifulSoup, Tag

from ultron.core.rules.hard_filters_data import STRONG_REMOTE_POSITIVE_TERMS


def hidden_job_element(tag: Tag) -> bool:
    """Recognize hidden, navigational or inert sections of employer pages."""
    return (tag.name in {"nav", "footer", "template", "form", "script", "style", "noscript"} or tag.has_attr("hidden")
            or tag.get("aria-hidden") == "true" or tag.get("role") == "navigation")


def visible_job_element(tag: Tag) -> bool:
    """Check a potential vacancy and its ancestors without walking an arbitrarily deep tree."""
    return all(depth < 32 and not hidden_job_element(node) for depth, node in enumerate(chain([tag], tag.parents)))


REMOTE_HINT_TERMS = ("remote", "remoto", "telecommute", "distributed", "work from home")
# Explicit workplace-conflict terms (hybrid/onsite). A bare "office" mention is NOT a
# workplace signal — incidental lines like "Optional office in Berlin" must not match.
REMOTE_CONFLICT_TERMS = ("hybrid", "on-site", "onsite", "in-office")
REMOTE_TECH_CONTEXT = (
    "remote monitoring",
    "remote access",
    "remote procedure",
    "remote sensing",
    "remote desktop",
    "remote connection",
    "distributed systems",
    "distributed computing",
    "distributed database",
    "distributed architecture",
)
STRONG_REMOTE_PHRASES = (*STRONG_REMOTE_POSITIVE_TERMS, "remote position", "work from home")


# Thresholds stay low so short real postings are kept; a false positive would drop a posting.
CHALLENGE_TEXT_LIMIT = 1000
SHELL_TEXT_LIMIT = 120
# Whole words only: "recaptcha" badges on real forms, "captchaless" or "security checker" do not count.
_CHALLENGE_RE = re.compile(r"(?<![a-z])(?:captchas?|verify you are human|just a moment|checking your browser)(?![a-z])")
# "security check" also appears in real postings ("applicants must pass a security check"), so it only counts
# together with browser-challenge wording.
_SECURITY_CHECK_RE = re.compile(r"(?<![a-z])security check(?![a-z])")
_CHALLENGE_CONTEXT_RE = re.compile(r"(?<![a-z])(?:browser|javascript|cookies|cloudflare|ray id|robot)(?![a-z])")
# A "Client Challenge" interstitial asks to enable JavaScript; "client challenge" alone is ordinary posting prose.
_CLIENT_CHALLENGE_RE = re.compile(r"(?<![a-z])client challenge(?![a-z])")
_JAVASCRIPT_RE = re.compile(r"(?<![a-z])javascript(?![a-z])")


def script_placeholder(text: str) -> bool:
    """Whether the only visible content is the app's request to enable JavaScript."""
    return collapse_whitespace(text).casefold().rstrip(".") == "you need to enable javascript to run this app"


def is_challenge_text(visible: str) -> bool:
    """Identify a short browser challenge in rendered page text."""
    low = " ".join(visible.lower().split())  # join text nodes even when a phrase spans tags
    return len(visible) < CHALLENGE_TEXT_LIMIT and bool(
        _CHALLENGE_RE.search(low)
        or (_SECURITY_CHECK_RE.search(low) and _CHALLENGE_CONTEXT_RE.search(low))
        or (_CLIENT_CHALLENGE_RE.search(low) and _JAVASCRIPT_RE.search(low))
    )


_CHALLENGE_TITLES = frozenset({
    "attention required", "just a moment", "one more step", "security check",
    "client challenge", "verify you are human", "checking your browser",
})
_CHALLENGE_INSTRUCTIONS = ("verify you are human", "checking your browser", "complete the captcha")


def strict_challenge_html(html: str) -> bool:
    """Confirm an interstitial before quarantining its host across stages."""
    if not html.lstrip().startswith("<"):
        return False
    visible = html_to_text(html)
    if not is_challenge_text(visible):
        return False
    soup = BeautifulSoup(html, "html.parser")
    title = " ".join(soup.title.get_text().lower().split()) if soup.title else ""
    title = title.partition("|")[0].rstrip(".!?… ")
    return title in _CHALLENGE_TITLES or visible.lower().removeprefix("please ").startswith(_CHALLENGE_INSTRUCTIONS)


_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "figcaption", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
    "table", "td", "th", "tr", "ul",
})


def html_to_text(raw: str) -> str:
    """The visible text of an HTML fragment (entities decoded), one non-empty line per block.

    Only block elements and ``<br>`` start a new line; inline formatting (``<strong>German</strong> required``)
    stays on one line so a clause is never split.
    """
    if not raw:
        return ""
    soup = BeautifulSoup(html_lib.unescape(raw), "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    lines = (collapse_whitespace(line) for line in soup.get_text("").splitlines())
    return "\n".join(line for line in lines if line)


def collapse_whitespace(value: str) -> str:
    """Collapse consecutive whitespace runs in ``value`` to single spaces and strip ends."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def same_text(left: str, right: str) -> bool:
    """Return True if two strings match ignoring whitespace runs and case."""
    return collapse_whitespace(left).casefold() == collapse_whitespace(right).casefold()


def looks_remote(text: str) -> bool:
    """True only for genuine remote-work hints (no hybrid/onsite conflict terms)."""
    low = collapse_whitespace(text).lower()
    if not low:
        return False
    if any(token in low for token in REMOTE_TECH_CONTEXT):
        return False
    return any(token in low for token in REMOTE_HINT_TERMS)


def looks_remote_workplace(text: str) -> bool:
    """True for remote hints OR explicit hybrid/onsite conflict terms.

    Used where workplace-policy lines must be captured so downstream filters can
    reject hybrids; a bare "office" mention is intentionally not a signal.
    """
    low = collapse_whitespace(text).lower()
    if not low:
        return False
    if any(phrase in low for phrase in STRONG_REMOTE_PHRASES):
        return True
    if looks_remote(text):
        return True
    return any(token in low for token in REMOTE_CONFLICT_TERMS)


def dedupe_join(values: Iterable[str], *, limit: int = 4) -> str:
    """Join unique non-empty values in order up to ``limit`` items."""
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        clean = collapse_whitespace(value)
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        output.append(clean)
        if len(output) >= limit:
            break
    return " | ".join(output)


EVIDENCE_SENTENCE_BREAK = re.compile(r"[\r\n]+|(?<=[.!?]) (?=[A-Z])")


BODY_SCAN_LIMIT = 80_000
_CONTINUATION = re.compile(r"(?:unless|except|provided)\b", re.IGNORECASE)
_DANGLING = re.compile(r"\b(?:is|are|be|must|not|in|from|within|of|to|and|or|es|de|en|desde|est|pas)\Z", re.IGNORECASE)
_SENTENCE_END = ".!?"
_INLINE_PUNCTUATION = ".,;:!?"


def _append_fragment(lines: list[list[str]], fragment: str) -> None:
    if not lines or not lines[-1][-1] or not fragment:
        lines.append([fragment])
        return
    previous = lines[-1][-1]
    if fragment[0] in _INLINE_PUNCTUATION or _CONTINUATION.match(fragment) or (
        previous[-1] not in _SENTENCE_END and (fragment[0].islower() or _DANGLING.search(previous))
    ):
        lines[-1].append(fragment)
    else:
        lines.append([fragment])


def evidence_sentences(body: str) -> list[str]:
    """Split bounded source text while retaining wrapped clauses and inline punctuation."""
    lines: list[list[str]] = []
    for line in body[:BODY_SCAN_LIMIT].splitlines():
        # ATS text may use newlines between inline HTML nodes as well as paragraphs.
        for fragment in EVIDENCE_SENTENCE_BREAK.split(line.strip()):
            _append_fragment(lines, fragment)
    sentences = [
        group[0] + "".join(part if part[0] in _INLINE_PUNCTUATION else f" {part}" for part in group[1:])
        for group in lines
    ]
    # When the scan stops mid-body, the final line may be a partial sentence.
    if len(body) > BODY_SCAN_LIMIT and sentences:
        sentences.pop()
    return list(dict.fromkeys(" ".join(line.split()) for line in sentences if line.strip()))
