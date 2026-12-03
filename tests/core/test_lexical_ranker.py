from datetime import date

import pytest

from ultron.core.ranker.lexical import LexicalRanker


def dossier(identity, company, title, **facts):
    return {"id": identity, "company": company, "title": title, "status": "open", **facts}


def test_relevance_and_exclusions_are_soft():
    ranker = LexicalRanker({"criteria": {
        "target_titles": ["Clinical Nurse"], "excluded_titles": ["student"],
        "location_scope": {"preferred": ["Quebec"]}, "specialties": ["Pediatrics"],
    }}, today=date(2026, 11, 26))
    relevant = dossier("a", "Regional Health", "Clinical Nurse", location="QuÃ©bec", role_excerpt="Pediatrics")
    noise = dossier("b", "Another", "Office Clerk", role_excerpt="Worked with a clinical nurse", location="Australia")
    excluded = dossier("c", "School", "Clinical Nurse (Student)", location="QuÃ©bec", role_excerpt="Pediatrics")
    result = ranker.shortlist([noise, excluded, relevant], 10)
    assert result[0] == relevant
    assert {row["id"] for row in result} == {"a", "b", "c"}


def test_open_first_diversity_and_freshness():
    ranker = LexicalRanker({}, query="nurse", today=date(2026, 11, 26))
    rows = [dossier(str(i), "Acme", f"Nurse {i}", posted="2026-11-10") for i in range(6)]
    rows.extend([
        dossier("open", "Other", "Technician", posted="2026-11-26", memory="new", source="watch"),
        {**rows[0], "status": "listed", "board": "greenhouse:acme"},
        {**dossier("listed", "Different", "Nurse"), "status": "listed"},
        dossier("dupe", "ACME", "Nurse 1", posted="2026-11-12"),
    ])
    ranked = ranker.shortlist(rows, 10)
    assert sum(row["company"].casefold() == "acme" for row in ranked) == 3
    assert sum(row["title"] == "Nurse 1" for row in ranked) <= 1
    assert ranked[-1]["id"] == "listed"
    assert all(row["status"] == "open" for row in ranked[:-1])


def test_production_evidence_and_scoped_location_outrank_title_only():
    profile = {"criteria": {"target_titles": ["Senior AI Engineer"],
                            "role_signal_terms": ["large language model", "retrieval augmented generation", "production"],
                            "location_scope": {"preferred": ["Spain", "Remote EU"]}}}
    ranker = LexicalRanker(profile, query="Senior AI Engineer Remote Spain")
    viable = dossier("viable", "Example", "AI Engineer", location="Spain", remote="Remote",
                     role_excerpt="In production, own retrieval augmented generation and large language model evaluation.")
    overseas = dossier("overseas", "Example", "Senior AI Engineer", location="Australia", remote="Remote",
                        role_excerpt=viable["role_excerpt"])
    assert ranker.ordered([overseas, viable])[0] == viable


def test_discovery_keeps_distinct_roles_and_locations_before_judgment():
    ranker = LexicalRanker({}, query="Engineer")
    rows = [dossier(str(i), "Example", "Engineer", location=str(i)) for i in range(5)]
    rows.append(dossier("duplicate", "example", "Engineer", location="4"))
    assert [r["id"] for r in ranker.shortlist(rows, 10, diversify=False)] == list("01234")


def test_explicit_home_country_evidence_overrides_foreign_location_penalty():
    profile = {"criteria": {"target_titles": ["AI Engineer"],
                            "location_scope": {"preferred": ["Spain"]}}}
    ranker = LexicalRanker(profile)
    role = dossier("remote", "Example", "AI Engineer", location="Berlin, Germany", remote="Remote",
                   geo_excerpt="Candidates can work remotely from anywhere in Spain.")
    noise = dossier("onsite", "Other", "Office Assistant", location="Spain")
    assert ranker.ordered([noise, role])[0] == role


def test_quick_cap_retains_viable_postings_ahead_of_other_countries():
    profile = {"criteria": {
        "target_titles": ["Senior AI Engineer"],
        "specialties": ["production agents", "LLM evaluation", "retrieval", "observability"],
        "remote_policy": {"required": "full_remote"},
        "location_scope": {"preferred": ["Spain", "Remote Europe"]},
    }}
    role_evidence = "Build production agents, LLM evaluation, retrieval and observability."
    off_market = dossier("outside", "Other", "Senior AI Engineer", location="Poland", remote="Remote",
                         role_excerpt=role_evidence)
    viable = dossier("local", "Local", "Applied Research Engineer", location="Spain", remote="Remote", status="listed")
    cross_border = dossier("europe", "Distributed", "Applied Research Engineer", location="Poland", remote="Remote",
                           geo_excerpt="We hire remotely across the EU.")
    ranker = LexicalRanker(profile)

    result = ranker.shortlist([off_market, viable, cross_border], 2, diversify=False)

    assert [row["id"] for row in result] == ["europe", "local"]


@pytest.mark.parametrize("title_location", ["city", "country"])
def test_review_defers_title_family_overflow_without_losing_postings(title_location):
    ranker = LexicalRanker({}, query="Engineer", today=date(2026, 12, 3))
    cities = ("Vigo", "Madrid", "Barcelona", "Bilbao", "Valencia")
    variants = []
    for i, city in enumerate(cities):
        location = f"{city}, Spain"
        suffix = city if title_location == "city" else location
        variants.append(dossier(f"a{i}", "Acme", f"Engineer - {suffix}", location=location, posted="2026-12-03"))
    other = dossier("b", "Other", "Engineer", location="Spain")
    rows = ranker.review_order([*variants, other])

    assert [row["id"] for row in rows] == ["a0", "a1", "a2", "b", "a3", "a4"]
    assert ranker.review_order(variants) == variants


def test_review_preserves_market_and_read_status_tiers():
    profile = {"criteria": {"remote_policy": {"required": "full_remote"},
                            "location_scope": {"preferred": ["Spain"]}}}
    ranker = LexicalRanker(profile, query="Engineer", today=date(2026, 12, 3))
    open_roles = [dossier(f"a{i}", "Acme", f"Engineer {i}", location="Spain", remote="Remote") for i in range(4)]
    listed = dossier("listed", "Other", "Engineer", status="listed", location="Spain", remote="Remote")
    restricted = dossier("restricted", "Third", "Engineer", location="Poland", remote="Remote")
    rows = ranker.review_order([restricted, listed, *open_roles])

    assert [row["id"] for row in rows] == ["a0", "a1", "a2", "a3", "listed", "restricted"]


def test_review_does_not_group_employers_without_names():
    ranker = LexicalRanker({}, query="Engineer", today=date(2026, 12, 3))
    anonymous = [dossier(str(i), "", "Engineer", posted="2026-12-03") for i in range(5)]
    named = dossier("named", "Other", "Engineer")
    rows = ranker.review_order([*anonymous, named])

    assert rows == [*anonymous, named]


def test_review_matches_a_location_variant_to_its_title_with_a_specialty():
    ranker = LexicalRanker({}, query="Engineer", today=date(2026, 12, 3))
    roles = [dossier("base", "Acme", "Engineer - Platform", location="Spain", posted="2026-12-03")]
    for city in ("Madrid", "Vigo", "Bilbao"):
        roles.append(dossier(city, "Acme", f"Engineer - Platform - {city}", location=f"{city}, Spain",
                             posted="2026-12-03"))
    lower = dossier("other", "Other", "Engineer")

    assert [row["id"] for row in ranker.review_order([*roles, lower])] == [
        "base", "Madrid", "Vigo", "other", "Bilbao",
    ]


@pytest.mark.parametrize(
    ("changed", "deferred"),
    [
        ({}, True),
        ({"board": "ashby:other"}, False),
        ({"title": "Engineer - Vigo"}, False),
        ({"title": "Engineer (Spain)"}, False),
        ({"location": "Bogota, Colombia"}, False),
        ({"salary": "EUR 100000-130000 annual"}, False),
        ({"role_excerpt": "Own experiments and model decisions."}, False),
    ],
)
def test_review_defers_same_board_copies_with_matching_substantive_evidence(changed, deferred):
    ranker = LexicalRanker({}, query="Engineer", today=date(2026, 12, 3))
    facts = {
        "board": "ashby:acme",
        "posted": "2026-12-03",
        "role_excerpt": ("Develop robust services and operational tools for production software."
                         " Own reliable deployments, model monitoring and incident coordination."
                         " Work with product leaders on planning and technical experimentation."),
        "salary": "EUR 85000-100000 annual",
    }
    first = dossier("first", "Acme", "Engineer", location="Madrid, Spain", **facts)
    copy_facts = {"location": "Vigo, Spain", **facts, **changed}
    copy_title = copy_facts.pop("title", "Engineer")
    copy = dossier("copy", "Acme", copy_title, **copy_facts)
    distinct = dossier("distinct", "Other", "Engineer")

    ranked = ranker.review_order([first, copy, distinct])

    assert [row["id"] for row in ranked] == (
        ["first", "distinct", "copy"] if deferred else ["first", "copy", "distinct"]
    )


@pytest.mark.parametrize("market", ["", ", Spain"])
def test_review_does_not_defer_distinct_roles_at_the_same_employer(market):
    ranker = LexicalRanker({}, query="Engineer", today=date(2026, 12, 3))
    roles = [dossier(str(i), "Acme", f"Engineer - {specialty}{market}", location="Remote", posted="2026-12-03")
             for i, specialty in enumerate(("Security", "Data", "Platform", "Sourcing", "Observability"))]
    lower = dossier("other", "Other", "Engineer")
    rows = ranker.review_order([*roles, lower])

    assert rows == [*roles, lower]
