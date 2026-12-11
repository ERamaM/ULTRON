from __future__ import annotations

import pytest

from ultron.core.models import FinalRow
from ultron.core.ranker import dedupe_final_rows, normalize_title_for_dedup
from ultron.core.ranker.final_rows import RoleIdentityIndex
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

@pytest.mark.parametrize("unknown_first", [False, True])
def test_a_missing_location_matches_only_one_confirmed_location_regardless_of_order(unknown_first):
    unknown = _row(location="", apply_url="https://boards.greenhouse.io/acme/jobs/9")
    paris = _row(location="Paris", apply_url="https://boards.greenhouse.io/acme/jobs/1")
    lyon = _row(location="Lyon", apply_url="https://boards.greenhouse.io/acme/jobs/2")
    rows = [unknown, paris, lyon] if unknown_first else [paris, lyon, unknown]

    kept, duplicates = dedupe_final_rows(rows)

    assert kept == [paris, lyon] and duplicates == [unknown]
    index = RoleIdentityIndex()
    for row in rows:
        index.add(row)
    assert index.unique_count == 2


def test_a_url_that_resolves_an_unknown_location_remains_in_its_original_group():
    unknown = _row(location="", apply_url="https://boards.greenhouse.io/acme/jobs/9")
    paris = _row(location="Paris")
    lyon_same_url = _row(location="Lyon")
    lyon_other_url = _row(location="Lyon", apply_url="https://boards.greenhouse.io/acme/jobs/2")
    rows = [unknown, paris, lyon_same_url, lyon_other_url]

    kept, duplicates = dedupe_final_rows(rows)

    assert kept == [paris, lyon_other_url]
    assert duplicates == [unknown, lyon_same_url]
    index = RoleIdentityIndex()
    assert [index.add(row) for row in rows] == [True, False, False, True]
    assert index.unique_count == 2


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



def test_verified_employer_variant_retains_the_groups_agent_keep_priority():
    fields = {"source_key": "greenhouse:acme", "source_type": "ats_api", "provider_job_key": "greenhouse:acme:77"}
    judged = _row(**fields, location="Spain", unverified_employer=True)
    verified = _row(**fields, location="Remote - EU", apply_url="https://boards.greenhouse.io/acme/jobs/2")
    agent_keeps = {id(judged)}

    kept, duplicates = dedupe_final_rows([judged, verified], merge_locations=True, agent_keeps=agent_keeps)

    assert kept == [verified] and duplicates == [judged]
    assert id(verified) in agent_keeps
    assert not verified.unverified_employer


def test_merged_location_list_reads_bounded_fields():
    # Codex security review of #223: a crafted board's huge location fields must not grow the merged list unbounded.
    rows = [_row(location="; ".join(f"Place {copy}-{n}" for n in range(5000)), apply_url=f"https://x.com/j/{copy}",
                 source_key="greenhouse:acme", source_type="ats_api") for copy in range(2)]
    kept, _dupes = dedupe_final_rows(rows, merge_locations=True)
    assert kept[0].location.startswith("Place 0-0; Place 0-1;")
    assert kept[0].location.endswith(" more)") and len(kept[0].location) < 200


def test_provider_job_key_crosses_board_boundaries_but_not_source_boundaries():
    common_key = "greenhouse:us:301"
    parent = _row(company="Parent", source_type="ats_api", source_key="greenhouse:parent", provider_job_key=common_key)
    child = _row(company="Subsidiary", apply_url="https://boards.greenhouse.io/sub/jobs/42",
                 source_type="ats_api", source_key="greenhouse:sub", provider_job_key=common_key, unverified_employer=True)
    other = _row(company="Other", apply_url="https://boards.greenhouse.io/other/jobs/42",
                 source_type="ats_api", source_key="greenhouse:other", provider_job_key="greenhouse:eu:301")
    web = _row(company="From web", apply_url="https://example.test/jobs/42",
               source_type="web_search", provider_job_key=common_key)
    kept, duplicates = dedupe_final_rows([child, parent, other, web], merge_locations=True)
    assert kept == [parent, other, web]
    assert duplicates == [child]
    assert "provider_job_key" not in parent.model_dump()


def test_provider_job_key_keeps_different_titles_apart():
    """One internal job reused for two openings with different titles stays two rows (campaign ab-fin, Canonical)."""
    common_key = "greenhouse:us:2832733"
    cost = _row(company="Canonical", title="Cost Accounting Manager",
                apply_url="https://job-boards.greenhouse.io/canonical/jobs/7980589",
                source_type="ats_api", source_key="greenhouse:canonical", provider_job_key=common_key)
    revenue = _row(company="Canonical", title="Revenue Accounting Manager",
                   apply_url="https://job-boards.greenhouse.io/canonical/jobs/5830044",
                   source_type="ats_api", source_key="greenhouse:canonical", provider_job_key=common_key)
    kept, duplicates = dedupe_final_rows([cost, revenue], merge_locations=True)
    assert kept == [cost, revenue]
    assert duplicates == []


def test_provider_job_key_group_keeps_the_confirmed_employer_over_a_higher_scored_guess():
    # Codex review of #241: the title in the group key must not switch off the confirmed-employer preference.
    common_key = "greenhouse:us:301"
    confirmed = _row(company="Parent", title="FP&A Manager", match_score=70, apply_url="https://boards.greenhouse.io/p/jobs/9",
                     source_type="ats_api", source_key="greenhouse:parent", provider_job_key=common_key)
    guessed = _row(company="Guessed", title="FP&A Manager", match_score=95, apply_url="https://boards.greenhouse.io/a/jobs/1",
                   source_type="ats_api", source_key="greenhouse:guess", provider_job_key=common_key,
                   unverified_employer=True)
    kept, duplicates = dedupe_final_rows([guessed, confirmed], merge_locations=True)
    assert kept == [confirmed]
    assert duplicates == [guessed]


def test_an_employer_posting_wins_over_its_himalayas_copy():
    # A/B session ab-fin2: Himalayas listings are kept when their only link is the Himalayas page; when the
    # employer's board lists the same job, the shortlist links the employer's posting.
    board = _row(title="Senior FP&A Analyst", company="Pvcase", apply_url="https://jobs.lever.co/pvcase/1",
                 eligibility="high", source_type="ats_api", source_key="lever:pvcase")
    copy = _row(title="Senior FP&A Analyst", company="Pvcase",
                apply_url="https://himalayas.app/companies/pvcase/jobs/senior-fp-a-analyst?utm_source=api",
                eligibility="confirmed", source_type="feed:role_himalayas", source_key="feed:role_himalayas")
    for rows in ([copy, board], [board, copy]):
        kept, dupes = dedupe_final_rows(rows)
        assert [row.apply_url for row in kept] == [board.apply_url] and dupes == [copy]
