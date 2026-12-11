"""No role-family or European vocabulary may be hardcoded in core Python code.

Role synonyms live in vocabulary packs, geography policy lives in ``geo_eu.py``, and offline
query translations live in the data-only ``localization_data.py`` module.
"""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

import pytest

import ultron.core

CORE = Path(ultron.core.__file__).resolve().parent
# Geography policy and market translation data can name countries and generic role domains.
EXCLUDED_FILES = {CORE / "rules" / "geo_eu.py", CORE / "discovery" / "localization_data.py"}
BANNED = re.compile(r"\b(?:machine[\s_-]+learning|llm|mlops|rag|spain|españa|espana)\b", re.IGNORECASE)
EXCEPTIONS: set[tuple[str, int]] = set()


def _offending_lines(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    hits: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE):
            continue
        if BANNED.search(token.string):
            rel = path.relative_to(CORE).as_posix()
            if (rel, token.start[0]) not in EXCEPTIONS:
                hits.append(f"{rel}:{token.start[0]}: {token.string.strip()[:80]}")
    return hits


def test_no_hardcoded_bias():
    files = [path for path in sorted(CORE.rglob("*.py")) if path not in EXCLUDED_FILES]
    assert files
    hits = [hit for path in files for hit in _offending_lines(path)]
    assert not hits, "hardcoded role vocabulary in core:\n" + "\n".join(hits)


def test_detector_ignores_comments_only():
    sample = '# machine learning is fine here\nX = "LLM"\n'
    hits = [
        token.string
        for token in tokenize.generate_tokens(io.StringIO(sample).readline)
        if token.type != tokenize.COMMENT and BANNED.search(token.string)
    ]
    assert hits == ['"LLM"']


def test_detector_bans_spain_but_not_identifiers():
    assert BANNED.search('"Remote from España"')
    assert BANNED.search("spain")
    assert not BANNED.search("remote_spain")
    assert not BANNED.search("SPAIN_NEGATION_TERMS")


# A/B session sl1: a profile living in Germany had postings that named only Spain marked "remote_spain" (the code of
# a remote job open to the profile's home country) and "confirmed", because the home signal read Spain whatever the
# profile's home was. The home signal follows the profile's own home country.
_GERMANY = {"location_scope": {"preferred": ["Berlin", "Germany"]}, "remote_policy": {"required": "any"}}


def _geography(location: str, criteria: dict):
    from ultron.core.final_row import prepare_geography
    from ultron.core.models import ExtractedJob

    job = ExtractedJob(title="Account Executive", company="Acme", location=location, remote_text=location,
                       body_text="Sell our software.", apply_url="https://jobs.example.test/1",
                       domain="jobs.example.test")
    return prepare_geography(job, criteria, geo="eu")[0]


def test_home_signal_follows_the_profile_home_country():
    other = _geography("Remote - Spain", _GERMANY)
    assert other.remote_policy != "remote_spain"
    assert other.eligibility != "confirmed"
    home = _geography("Remote - Germany", _GERMANY)
    assert (home.remote_policy, home.eligibility) == ("remote_spain", "confirmed")
    assert _geography("Remote - Deutschland", _GERMANY).eligibility == "confirmed"
    # An on-site job at home is confirmed, but no field calls it remote.
    onsite = _geography("Munich, Germany", _GERMANY)
    assert (onsite.remote_policy, onsite.eligibility) == (None, "confirmed")


def test_home_signal_keeps_spain_for_a_profile_in_spain_or_without_home():
    for criteria in ({"location_scope": {"preferred": ["Spain"]}}, {"location_scope": {"preferred": ["Remote EU"]}}):
        spain = _geography("Remote - Spain", criteria)
        assert (spain.remote_policy, spain.eligibility) == ("remote_spain", "confirmed")


def test_home_locality_confirms_only_a_profile_in_that_country():
    from ultron.core.final_row import _assemble_final_row
    from ultron.core.models import CandidateUrl, ExtractedJob, JobEvaluation

    job = ExtractedJob(title="Account Executive", company="Acme", location="Vigo, Pontevedra", remote_text="Onsite",
                       body_text="Sell our software.", apply_url="https://jobs.example.test/2",
                       domain="jobs.example.test")
    evaluation = JobEvaluation(verdict="keep", keep=True, is_senior=True, is_allowed_family=True,
                               is_full_remote=False, open_status_ok=True)
    row = _assemble_final_row(
        job, evaluation, heur_remote_policy=None, heur_eligibility=None, geo_red_flags=False, geo_risk_note="",
        candidate=CandidateUrl(query_id="q", query="", source_url=job.apply_url, normalized_url=job.apply_url,
                               domain=job.domain),
        profile_criteria={"role_focus_terms": ["account executive"], **_GERMANY}, geo="eu",
    )
    assert row.eligibility != "confirmed"


def test_home_signal_outside_europe_is_no_european_policy():
    from ultron.core.rules.hard_filters import classify_remote_policy

    assert classify_remote_policy("Remote - Spain", "other", home_countries=("brazil",)) == "remote_eu"
    assert classify_remote_policy("Remote - Brazil", "other", remote_text="Remote - Brazil",
                                  home_countries=("brazil",)) == "remote_other"


def test_a_remote_title_keeps_the_home_remote_code():
    # Codex review of #268: "Account Executive (Remote)" in "Germany" with no remote field lost its remote policy.
    from ultron.core.final_row import prepare_geography
    from ultron.core.models import ExtractedJob

    job = ExtractedJob(title="Account Executive (Remote)", company="Acme", location="Germany", remote_text="",
                       body_text="Sell our software.", apply_url="https://jobs.example.test/3",
                       domain="jobs.example.test")
    geography = prepare_geography(job, _GERMANY, geo="eu")[0]
    assert (geography.remote_policy, geography.eligibility) == ("remote_spain", "confirmed")


@pytest.mark.parametrize(("home", "location", "remote", "required", "expected"), [
    ("Germany", "Munich", "On-site", "any", "confirmed"),
    ("Germany", "Munich (On-site)", "", "any", "confirmed"),
    ("Germany", "Munich" + " " * 310 + ", Austria", "On-site", "any", "unknown"),
    ("Germany", "M\u00fcnchen", "Hybrid", "any", "confirmed"),
    ("Germany", "Munich, Austria", "On-site", "any", "unknown"),
    ("Germany", "Not a Munich workplace", "On-site", "any", "unknown"),
    ("Germany", "Munich", "Remote", "full_remote", "unknown"),
    ("Germany", "Munich", "Remote", "any", "unknown"),
    ("Germany", "Remote | Munich", "", "any", "unknown"),
    ("France", "Paris, TX", "On-site", "any", "unknown"),
    ("France", "US-Paris-HQ", "On-site", "any", "unknown"),
    ("France", "Ontario, Paris", "On-site", "any", "unknown"),
    ("Spain", "Valencia, Venezuela", "On-site", "any", "unknown"),
    ("Spain", "Valencia, Ontario", "On-site", "any", "unknown"),
    ("Spain", "Valencia", "On-site", "any", "confirmed"),
    ("Spain", "Madrid (on-site)", "On-site", "any", "confirmed"),
    ("Spain", "Hybrid - Madrid HQ", "Hybrid", "any", "confirmed"),
    ("Spain", "Vigo, Pontevedra", "On-site", "any", "confirmed"),
])
def test_backfill_requires_an_unqualified_structured_home_city(home, location, remote, required, expected):
    from ultron.core.final_row import _assemble_final_row
    from ultron.core.models import CandidateUrl, ExtractedJob, JobEvaluation

    url = "https://boards.greenhouse.io/example/jobs/1"
    job = ExtractedJob(title="Account Executive", company="Example", location=location, remote_text=remote,
                       body_text="Sell our software.", apply_url=url, domain="boards.greenhouse.io")
    evaluation = JobEvaluation(verdict="keep", keep=True, is_senior=True, is_allowed_family=True,
                               is_full_remote=False, open_status_ok=True)
    candidate = CandidateUrl(query_id="q", query="", source_url=url, normalized_url=url, domain=job.domain)
    row = _assemble_final_row(
        job, evaluation, heur_remote_policy=None, heur_eligibility=None, geo_red_flags=False, geo_risk_note="",
        candidate=candidate, geo="eu", profile_criteria={
            "role_focus_terms": ["account executive"], "remote_policy": {"required": required},
            "location_scope": {"preferred": [home, "Remote Europe"]},
        },
    )
    assert (row.eligibility, row.remote_policy) == (expected, "unknown")
