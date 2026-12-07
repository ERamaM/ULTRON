from __future__ import annotations

import pytest

from ultron.core.models import FinalRow
from ultron.core.ranker import dedupe_final_rows, normalize_title_for_dedup
from ultron.core.ranker.final_rows import (
    VERIFIED_FOUND_BY,
    RoleIdentityIndex,
    merge_cross_board_copies,
    same_posting_text,
)
from ultron.core.rules.geography import home_match_rank


def _row(**kw):
    base = {
        "title": "Senior ML Engineer",
        "company": "Acme",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
        "location": "Remote - EU",
        "remote_policy": "remote_eu",
        "eligibility": "high",
        "eligibility_evidence": "",
        "fit_signals": ["LLM"],
        "freshness": "recent",
    }
    base.update(kw)
    return FinalRow(**base)


def test_normalize_title_strips_noise():
    assert normalize_title_for_dedup("Senior ML Engineer (Remote)") == "senior ml engineer"
    assert normalize_title_for_dedup("Senior  ML   Engineer") == "senior ml engineer"


def test_same_url_always_dedupes_even_without_company():
    rows = [
        _row(company="company_not_found", apply_url="https://x.com/j/1"),
        _row(company="company_not_found", apply_url="https://x.com/j/1"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 1
    assert len(dupes) == 1


def test_title_variant_dedupes():
    rows = [
        _row(title="Senior ML Engineer", apply_url="https://x.com/j/1"),
        _row(title="Senior ML Engineer (Remote)", apply_url="https://x.com/j/2"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 1
    assert len(dupes) == 1


def test_distinct_locations_are_kept():
    rows = [
        _row(location="Madrid, Spain", apply_url="https://x.com/j/1"),
        _row(location="Berlin, Germany", apply_url="https://x.com/j/2"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 2
    assert dupes == []


def test_same_location_dedupes():
    rows = [
        _row(apply_url="https://x.com/j/1"),
        _row(apply_url="https://x.com/j/2"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 1
    assert len(dupes) == 1


@pytest.mark.parametrize(
    "first_changes,better_changes",
    [
        ({"evaluation_verdict": "unsure"}, {"evaluation_verdict": "keep"}),
        ({"eligibility": "unknown"}, {"eligibility": "high"}),
        ({"match_score": None}, {"match_score": 0}),
        ({"match_score": 60}, {"match_score": 90}),
        ({"location": "location_not_shown"}, {"location": "Madrid"}),
    ],
)
def test_best_duplicate_replaces_in_original_position(first_changes, better_changes):
    first = _row(**first_changes)
    other = _row(company="Other", apply_url="https://example.test/other")
    better = _row(**better_changes)
    assert dedupe_final_rows([first, other, better]) == ([better, other], [first])


def test_equal_duplicate_quality_preserves_first_arrival():
    first = _row(apply_url="https://example.test/1")
    later = _row(apply_url="https://example.test/2")
    assert dedupe_final_rows([first, later]) == ([first], [later])


def test_identity_count_matches_dedup_at_each_prefix():
    rows = [
        _row(location="Madrid", apply_url="https://example.test/1", evaluation_verdict="unsure"),
        _row(location="Berlin", apply_url="https://example.test/2"),
        _row(location="location_not_shown", apply_url="https://example.test/3"),
        _row(location="Madrid", apply_url="https://example.test/4"),
        _row(company="company_not_found", apply_url="https://example.test/1"),
        _row(company="company_not_found", apply_url=""),
        _row(company="company_not_found", apply_url=""),
    ]
    index = RoleIdentityIndex()
    for position, row in enumerate(rows, 1):
        index.add(row)
        assert index.unique_count == len(dedupe_final_rows(rows[:position])[0])
    assert index.unique_count == 4


@pytest.mark.parametrize(
    "title",
    [
        "Senior ML Engineer (Remote - EU)",
        "Senior ML Engineer [Hybrid]",
        "Senior ML Engineer (m/f/d)",
        "Senior ML Engineer (Remote, Spain)",
        "Senior ML Engineer (Remoto / Madrid)",
    ],
)
def test_normalize_title_strips_work_mode_and_location_parentheticals(title):
    assert normalize_title_for_dedup(title) == "senior ml engineer"


def test_normalize_title_keeps_specialty_parenthetical():
    assert normalize_title_for_dedup("Senior Engineer (Payments)") == "senior engineer payments"
    assert normalize_title_for_dedup("Senior Engineer (Payments, Remote)") == "senior engineer payments"


def test_distinct_specialty_parentheticals_are_kept():
    rows = [
        _row(title="Senior Engineer (Payments)", apply_url="https://x.com/j/1"),
        _row(title="Senior Engineer (Search)", apply_url="https://x.com/j/2"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 2
    assert dupes == []


def test_non_ascii_specialty_parentheticals_are_kept():
    assert normalize_title_for_dedup("Engineer (決済)") == "engineer 決済"
    assert normalize_title_for_dedup("Engineer (検索)") == "engineer 検索"
    assert normalize_title_for_dedup("Engineer (Remote, 決済)") == "engineer 決済"
    assert normalize_title_for_dedup("Engineer (Remote)") == "engineer"
    rows = [
        _row(title="Engineer (決済)", apply_url="https://x.com/j/1"),
        _row(title="Engineer (検索)", apply_url="https://x.com/j/2"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 2
    assert dupes == []


def test_location_variants_of_one_remote_posting_merge_into_one_row():
    rows = [
        _row(location="Bogota, Colombia", apply_url="https://x.com/j/1", source_key="greenhouse:acme", source_type="ats_api"),
        _row(location="Lima, Peru", apply_url="https://x.com/j/2", source_key="greenhouse:acme", source_type="ats_api"),
        _row(title="Senior Data Analyst", location="Lima, Peru", apply_url="https://x.com/j/3",
             source_key="greenhouse:acme", source_type="ats_api"),
        _row(location="Quito, Ecuador", apply_url="https://x.com/j/4", source_key="greenhouse:other-board", source_type="ats_api"),
    ]
    kept, dupes = dedupe_final_rows(rows, merge_locations=True)
    assert [row.apply_url for row in kept] == ["https://x.com/j/1", "https://x.com/j/3", "https://x.com/j/4"]
    assert kept[0].location == "Bogota, Colombia; Lima, Peru"
    assert [row.apply_url for row in dupes] == ["https://x.com/j/2"]


def test_on_site_location_variants_stay_apart_without_merging():
    rows = [
        _row(location="Dublin, Ireland", apply_url="https://x.com/j/1", source_key="greenhouse:hospital",
             source_type="ats_api", remote_policy="onsite"),
        _row(location="Cork, Ireland", apply_url="https://x.com/j/2", source_key="greenhouse:hospital",
             source_type="ats_api", remote_policy="onsite"),
    ]
    kept, dupes = dedupe_final_rows(rows)
    assert len(kept) == 2 and dupes == []


def test_remote_variants_merge_for_a_profile_that_takes_any_work_mode():
    # Live (campaign E06): one remote ClickHouse role came back as four rows (Spain, Germany, Netherlands,
    # Portugal) for a profile open to on-site work too; the kept Spain row now lists the other countries.
    rows = [
        _row(location="Germany", apply_url="https://x.com/j/2", source_key="ashby:acme", source_type="ats_api",
             evaluation_verdict="unsure"),
        _row(location="Spain", apply_url="https://x.com/j/9", source_key="ashby:acme", source_type="ats_api",
             remote_policy="remote_spain"),
        _row(location="Portugal", apply_url="https://x.com/j/3", source_key="ashby:acme", source_type="ats_api",
             evaluation_verdict="unsure"),
    ]
    assert len(dedupe_final_rows([row.model_copy() for row in rows])[0]) == 3  # not known to be remote
    kept, dupes = dedupe_final_rows(rows, remote_rows={id(row) for row in rows})
    assert [row.apply_url for row in kept] == ["https://x.com/j/9"]
    assert kept[0].location == "Spain; Germany; Portugal"
    assert len(dupes) == 2

def test_the_merged_row_is_the_same_whatever_order_the_cities_arrive_in():
    def rows():
        return [
            _row(location="Lima, Peru", apply_url="https://x.com/j/2", source_key="greenhouse:acme", source_type="ats_api"),
            _row(location="Bogota, Colombia", apply_url="https://x.com/j/1", source_key="greenhouse:acme", source_type="ats_api"),
        ]
    forward = dedupe_final_rows(rows(), merge_locations=True)[0]
    backward = dedupe_final_rows(rows()[::-1], merge_locations=True)[0]
    assert [row.apply_url for row in forward] == [row.apply_url for row in backward] == ["https://x.com/j/1"]

def test_web_results_on_different_domains_never_merge():
    rows = [
        _row(location="Madrid, Spain", apply_url="https://careers.acme.example/jobs/1", source_type="web_search",
             source_key="web_search"),
        _row(location="Lisbon, Portugal", apply_url="https://acme-jobs.attacker.example/a", source_type="web_search",
             source_key="web_search"),
    ]
    kept, dupes = dedupe_final_rows(rows, merge_locations=True)
    assert [row.apply_url for row in kept] == [row.apply_url for row in rows] and dupes == []

def test_web_results_on_tenants_of_one_shared_ats_host_never_merge():
    rows = [
        _row(location="Madrid, Spain", apply_url="https://jobs.lever.co/acme/1", source_type="web_search",
             source_key="web_search"),
        _row(location="Lisbon, Portugal", apply_url="https://jobs.lever.co/attacker/1", source_type="web_search",
             source_key="web_search"),
    ]
    kept, dupes = dedupe_final_rows(rows, merge_locations=True)
    assert len(kept) == 2 and dupes == []

def test_location_variant_at_a_home_place_represents_the_merged_row():
    # Issue #177: the copy in the profile's country is the one whose link and location lead the row.
    rows = [
        _row(location="Lisbon, Portugal", apply_url="https://x.com/j/1", source_key="greenhouse:acme",
             source_type="ats_api"),
        _row(location="Madrid, Spain", apply_url="https://x.com/j/2", source_key="greenhouse:acme",
             source_type="ats_api"),
    ]
    kept, dupes = dedupe_final_rows(rows, merge_locations=True,
                                    home_rank=lambda row: (int("Spain" not in row.location),))
    assert [row.apply_url for row in kept] == ["https://x.com/j/2"]
    assert kept[0].location == "Madrid, Spain; Lisbon, Portugal"
    assert [row.apply_url for row in dupes] == ["https://x.com/j/1"]


def test_copy_naming_only_the_home_country_beats_one_that_also_names_another():
    # Issue #215 (campaign C26): "Remote - Portugal" listed "Spain; Portugal" and won over "Remote - Spain" on its
    # smaller URL, as both named Spain. The copy whose title and location name no other country leads the row.
    criteria = {"location_scope": {"preferred": ["Spain", "Remote EU"]}}
    rows = [
        _row(title="LLM Engineer (Remote - Portugal)", location="Spain; Portugal", apply_url="https://x.com/j/1",
             source_key="ashby:acme", source_type="ats_api"),
        _row(title="LLM Engineer (Remote - Spain)", location="Spain", apply_url="https://x.com/j/2",
             source_key="ashby:acme", source_type="ats_api"),
        _row(title="LLM Engineer (Remote - Europe)", location="Europe", apply_url="https://x.com/j/0",
             source_key="ashby:acme", source_type="ats_api"),
    ]
    kept, dupes = dedupe_final_rows(rows, merge_locations=True,
                                    home_rank=lambda row: home_match_rank(row.location, row.title, criteria))
    assert [row.title for row in kept] == ["LLM Engineer (Remote - Spain)"]
    assert kept[0].location == "Spain; Portugal; Europe"
    assert len(dupes) == 2


@pytest.mark.parametrize(("location", "title", "rank"), [
    ("Spain", "Engineer (Remote - Spain)", (0, 0, 0)),
    ("Spain; Portugal", "Engineer (Remote - Portugal)", (0, 0, 1)),
    ("Yerevan; Spain; Serbia", "Engineer", (0, 1, 2)),
    ("Europe", "Engineer", (1, 1, 0)),
    ("Lisbon, Portugal", "Engineer", (1, 1, 1)),
])
def test_home_match_rank_orders_copies_by_home_fit(location, title, rank):
    criteria = {"location_scope": {"preferred": ["Spain", "Remote EU"]}}
    assert home_match_rank(location, title, criteria) == rank


_SHARED_BODY = "\n".join(f"Line {n}: we are building an agent-native search platform, the web access layer for AI systems."
                         for n in range(6))
_PARENT_BODY = "About Nebius\n" + _SHARED_BODY + "\nPerks"
_SUBSIDIARY_BODY = "Tavily is part of Nebius\n" + _SHARED_BODY


def _board_row(company: str, url: str, **kw):
    return _row(company=company, title="Staff Applied AI Researcher (Agentic Search)", apply_url=url,
                location="Amsterdam, Netherlands; Remote - Europe", source_type="ats_api",
                source_key=f"greenhouse:{company.lower()}", **kw)


def _merge(rows, bodies):
    return merge_cross_board_copies(rows, lambda row: bodies.get(id(row), ""))


def test_a_subsidiarys_copy_of_its_parents_posting_is_one_row():
    # Issue #215 (campaign C26): Tavily's board listed the Nebius posting, its page naming Nebius.
    rows = [_board_row("Tavily", "https://job-boards.greenhouse.io/tavily/jobs/2"),
            _board_row("Nebius", "https://boards.greenhouse.io/nebius/jobs/9"),
            _row(title="Other role", apply_url="https://x.com/j/9")]
    kept, dupes = _merge(rows, {id(rows[0]): _SUBSIDIARY_BODY, id(rows[1]): _PARENT_BODY})
    assert [row.company for row in kept] == ["Nebius", "Acme"]  # the named employer, in the first copy's place
    assert [row.company for row in dupes] == ["Tavily"]


def test_a_copy_never_displaces_the_posting_it_copied():
    # Codex security review of #223: a board that copies a posting (and so names its employer) never wins, even
    # with a better verdict or an earlier-sorting link.
    real = _board_row("Nebius", "https://boards.greenhouse.io/nebius/jobs/9", evaluation_verdict="unsure")
    copy = _board_row("Copycat", "https://boards.greenhouse.io/aaa/jobs/1", evaluation_verdict="keep")
    kept, dupes = _merge([copy, real], {id(copy): "Nebius\n" + _PARENT_BODY, id(real): _PARENT_BODY})
    assert kept == [real] and dupes == [copy]


def _bullets(topic: str) -> str:
    return "\n".join(f"- {topic} task {n}" for n in range(40))


def test_shared_boilerplate_never_makes_two_vacancies_one():
    # Codex review of #223: shared equal-opportunity paragraphs with different short responsibility bullets.
    policy = "\n".join(f"Policy {n}: we are an equal opportunity employer and welcome applicants of every background."
                       for n in range(4))
    first = _board_row("Nebius", "https://boards.greenhouse.io/nebius/jobs/9")
    second = _board_row("Tavily", "https://job-boards.greenhouse.io/tavily/jobs/2")
    bodies = {id(first): _bullets("Python backend") + "\n" + policy,
              id(second): "Part of Nebius\n" + _bullets("Java cloud") + "\n" + policy}
    assert _merge([first, second], bodies) == ([first, second], [])


@pytest.mark.parametrize("change", ["web_copy", "other_location", "other_text", "same_employer", "both_verified",
                                    "no_relation"])
def test_rows_that_are_not_one_posting_on_two_boards_never_merge(change):
    first = _board_row("Nebius", "https://boards.greenhouse.io/nebius/jobs/9")
    second = _board_row("Tavily", "https://job-boards.greenhouse.io/tavily/jobs/2")
    bodies = {"first": _PARENT_BODY, "second": _SUBSIDIARY_BODY}
    if change == "web_copy":
        second = second.model_copy(update={"source_type": "web_search", "source_key": "web_search"})
    elif change == "other_location":
        second = second.model_copy(update={"location": "London, United Kingdom"})
    elif change == "other_text":
        bodies["second"] = "Part of Nebius\n" + "\n".join(
            f"Line {n}: a different description of a different job at another firm, quite long." for n in range(6))
    elif change == "same_employer":
        second = second.model_copy(update={"company": "Nebius", "source_key": "greenhouse:nebius"})
    elif change == "both_verified":
        first = first.model_copy(update={"found_by": VERIFIED_FOUND_BY})
        second = second.model_copy(update={"found_by": VERIFIED_FOUND_BY})
    else:
        bodies["second"] = _SHARED_BODY  # neither page names the other employer
    kept, dupes = _merge([first, second], {id(first): bodies["first"], id(second): bodies["second"]})
    assert kept == [first, second] and dupes == []


def test_when_each_page_names_the_other_the_better_row_represents_the_posting():
    first = _board_row("Nebius", "https://boards.greenhouse.io/nebius/jobs/9", evaluation_verdict="unsure")
    second = _board_row("Tavily", "https://job-boards.greenhouse.io/tavily/jobs/2", evaluation_verdict="keep")
    kept, dupes = _merge([first, second], {id(first): "Tavily\n" + _PARENT_BODY, id(second): _SUBSIDIARY_BODY})
    assert kept == [second] and dupes == [first]


def test_same_posting_text_needs_most_of_the_shorter_body():
    assert same_posting_text("intro\n" + _SHARED_BODY, _SHARED_BODY + "\nmore")
    assert not same_posting_text(_SHARED_BODY.split("\n", 1)[0], _SHARED_BODY)  # shorter body under the minimum
    assert not same_posting_text("", "")
