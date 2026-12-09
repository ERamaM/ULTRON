from ultron.core.discovery.localized_queries import localized_role_titles
from ultron.core.discovery.query_plan import build_query_plan, work_mode_term

INTENT = "(jobs OR careers OR apply)"


def _profile(titles, preferred, **criteria):
    return {"criteria": {"target_titles": titles, "location_scope": {"preferred": preferred}, **criteria}}


def test_plan_without_templates_carries_intent_region_and_remote():
    titles = ["Store Manager", "Area Manager", "Retail Supervisor"]
    regions = ["Ontario", "Remote Canada"]
    profile = _profile(titles, regions, remote_policy={"required": "full_remote"})
    plan = build_query_plan(profile, 20)
    assert plan[:3] == [
        f'"Store Manager" Ontario remote {INTENT}',
        f'"Area Manager" Remote Canada {INTENT}',
        f'"Retail Supervisor" Ontario remote {INTENT}',
    ]
    assert len(plan) == len(set(plan)) == len(titles) * len(regions)
    for query in plan:
        assert query.endswith(INTENT) and any(region in query for region in regions)
        assert "remote" in query.casefold() and "Canada remote" not in query


def test_plan_without_geography_still_has_job_intent():
    plan = build_query_plan({"criteria": {"target_titles": ["Welder"], "work_mode": "onsite"}}, 5)
    assert plan == [f'"Welder" onsite {INTENT}']
    assert build_query_plan({"criteria": {"target_titles": ['Line "Cook"']}}, 5) == [f'"Line Cook" {INTENT}']
    assert build_query_plan({"criteria": {"target_titles": []}}, 5) == []


def test_template_regions_win_over_profile_locations():
    profile = _profile(["Pharmacist"], ["Lisbon"])
    profile["query_templates"] = {"regions": ["Remote EMEA"], "site_scopes": ["site:jobs.lever.co"]}
    assert build_query_plan(profile, 4) == [
        f'"Pharmacist" Remote EMEA {INTENT}', f'site:jobs.lever.co "Pharmacist" Remote EMEA {INTENT}',
    ]


def test_work_mode_term():
    assert work_mode_term({"criteria": {"remote_policy": {"required": "full_remote"}}}) == "remote"
    assert work_mode_term({"criteria": {"work_mode": ["hybrid"]}}) == "hybrid"
    assert work_mode_term({"criteria": {"work_mode": ["hybrid", "onsite"]}}) == ""
    assert work_mode_term({}) == ""


def test_controller_translation_is_not_the_device_word():
    profile = _profile(["Financial Controller"], ["Madrid", "Lisboa"])
    titles = localized_role_titles(profile, ("es", "pt"))
    assert titles == {"es": ("Controller Financiero",), "pt": ("Controller Financeiro",)}


def test_localized_plan_fillers_keep_the_work_mode():
    profile = _profile(["Process Engineer", "Quality Engineer"], ["Spain", "Madrid"], work_mode="hybrid")
    english = [query for query in build_query_plan(profile, 20) if query.endswith(INTENT)]
    assert english and all(" hybrid " in query for query in english)
