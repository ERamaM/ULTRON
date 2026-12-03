from datetime import date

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
