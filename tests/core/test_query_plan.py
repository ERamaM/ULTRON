import pytest

from ultron.core.discovery.localized_queries import localized_role_titles
from ultron.core.discovery.query_plan import build_query_plan, work_mode_term
from ultron.core.web_search.query_builder import build_queries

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


@pytest.mark.parametrize("builder", [build_query_plan, build_queries])
def test_local_sector_queries_use_the_existing_plan_slots(builder):
    profile = _profile(
        ["Senior Brand Strategist", "Campaign Manager"], ["Ontario", "Quebec"],
        sectors=["consumer_retail", "finance_insurance"], remote_policy={"required": "full_remote"},
    )
    profile["query_templates"] = {"site_scopes": ["boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"]}
    cap = 12

    plan = builder(profile, cap)

    assert len(plan) == len(set(plan)) == cap
    assert any(query.startswith("site:") for query in plan)
    assert any(query.startswith('"Senior Brand Strategist" Ontario remote ') and query.endswith(INTENT)
               for query in plan)
    assert any(query.startswith('"Senior Brand Strategist" Ontario remote careers ') and '"retail"' in query
               for query in plan[:6])
    assert any(query.startswith('"Campaign Manager" Quebec remote careers ') and '"insurance"' in query
               for query in plan[:6])


@pytest.mark.parametrize("builder", [build_query_plan, build_queries])
def test_local_sector_queries_keep_the_local_language_share(builder):
    profile = _profile(["Process Engineer", "Quality Engineer"], ["Spain"], sectors=["manufacturing_industrial"])
    profile["query_templates"] = {"site_scopes": ["boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"]}

    plan = builder(profile, 12)

    assert len(plan) == len(set(plan)) == 12
    assert len([query for query in plan if "vacantes" in query]) == 4
    assert any(query.startswith('"Process Engineer" Spain careers') and '"manufacturing"' in query
               for query in plan[:6])


@pytest.mark.parametrize("builder", [build_query_plan, build_queries])
def test_profiles_without_a_sector_still_search_direct_careers(builder):
    profile = _profile(["Campaign Manager", "Brand Strategist"], ["Ontario"])
    profile["query_templates"] = {"site_scopes": ["boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"]}

    plan = builder(profile, 8)

    assert len(plan) <= 8
    assert '"Campaign Manager" Ontario careers' in plan[:5]
    assert len([query for query in plan if query.endswith(" careers")]) == 1


def test_sweep_uses_focus_terms_when_the_profile_has_no_target_titles():
    profile = _profile([], ["Mexico"], role_focus_terms=["Process Engineer"])

    plan = build_query_plan(profile, 12)

    assert len(plan) <= 12
    assert any(query.startswith('"Process Engineer" Mexico ') for query in plan)
    assert len([query for query in plan if "vacantes" in query]) == 4
    assert any('"Ingeniero de Procesos"' in query for query in plan)


def test_quick_explicit_override_never_injects_profile_sector_queries():
    profile = _profile(["Brand Strategist"], ["Ontario"], sectors=["consumer_retail"])

    plan = build_queries(profile, 12, query="advertising openings")

    assert plan and all("advertising openings" in query for query in plan)
    assert not any('"retail"' in query for query in plan)


def test_controller_translation_is_not_the_device_word():
    profile = _profile(["Financial Controller"], ["Madrid", "Lisboa"])
    titles = localized_role_titles(profile, ("es", "pt"))
    assert titles == {"es": ("Controller Financiero",), "pt": ("Controller Financeiro",)}


def test_localized_plan_fillers_keep_the_work_mode():
    profile = _profile(["Process Engineer", "Quality Engineer"], ["Spain", "Madrid"], work_mode="hybrid")
    english = [query for query in build_query_plan(profile, 20) if query.endswith(INTENT)]
    assert english and all(" hybrid " in query for query in english)


def _scoped_profile(scopes):
    profile = _profile(["Process Engineer", "Quality Engineer"], ["Spain"])
    profile["query_templates"] = {"site_scopes": scopes}
    return profile


def test_plans_never_carry_a_site_scope_on_a_blocked_host():
    # Session ab-mat1: a profile's site_scopes listed a vendor host that blocked_final_domains names.
    from ultron.core.discovery.blocked_sources import blocked_source_domains
    from ultron.core.discovery.query_plan import blocked_site_scopes

    blocked = f"jobs.{blocked_source_domains()[0]}"
    profile = _scoped_profile(["jobs.lever.co", blocked, f"site:{blocked.upper()}/careers", "teamtailor.com"])
    for plan in (build_query_plan(profile, 40), build_queries(profile, 40), build_queries(profile, 40, query="x")):
        hosts = {word.removeprefix("site:").casefold() for query in plan for word in query.split()
                 if word.startswith("site:")}
        assert hosts and not any(blocked in host for host in hosts)
    assert any(query.startswith("site:jobs.lever.co ") for query in build_query_plan(profile, 40))
    assert blocked_site_scopes(profile) == [blocked, f"{blocked.upper()}/careers"]
    assert blocked_site_scopes(_scoped_profile(["jobs.lever.co"])) == []
    assert blocked_site_scopes({"query_templates": {"site_scopes": "jobs.lever.co"}}) == []


def test_bundled_profiles_and_default_hosts_name_no_blocked_site_scope():
    import yaml

    from ultron.core.data_paths import data_dir
    from ultron.core.discovery.blocked_sources import is_blocked_host
    from ultron.core.discovery.query_plan import blocked_site_scopes
    from ultron.core.web_search.query_builder import ATS_HOSTS

    assert not [host for host in ATS_HOSTS if is_blocked_host(host)]
    paths = sorted(data_dir().rglob("*.yaml"))
    for path in paths:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and isinstance(document.get("query_templates"), dict):
            assert blocked_site_scopes(document) == [], path.name


def test_regional_denials_apply_to_profile_scopes_and_user_search_overrides():
    from ultron.core.discovery.query_plan import blocked_site_scopes
    from ultron.core.web_search.query_builder import build_queries

    denied = ["jobs.indeed.co.nz", "https://employers.glassdoor.co.in:443/jobs", "jp.michaelpage.co.jp", "remote.es"]
    allowed = "indeed.example.com"
    profile = _scoped_profile([*denied, allowed])
    assert blocked_site_scopes(profile) == denied
    for plan in (build_query_plan(profile, 40), build_queries(profile, 40)):
        assert any(f"site:{allowed}" in query for query in plan)
        assert not any(scope in query for scope in denied for query in plan)
    assert build_queries(profile, 10, query='engineer site:"jobs.indeed.co.nz:443"') == []


@pytest.mark.parametrize("cap", [20, 40, 120])
def test_sweep_searches_distinctive_local_specialties_and_core_roles_in_primary_market(cap):
    profile = _profile(
        ["Supply Chain Analyst", "Demand Planner", "Inventory Analyst"], ["Mexico", "Monterrey"],
        specialties=["Forecasting"], remote_policy={"required": "full_remote"},
    )
    profile["query_templates"] = {
        "regions": ["Ciudad de México", "Monterrey", "México"],
        "localized_titles": ["Analista de Inventarios", "Planeador de Demanda"],
        "specialties": ["Planeador de Demanda", "Planeación de demanda", "Control de inventarios"],
        "site_scopes": ["myworkdayjobs.com", "jobs.lever.co", "boards.greenhouse.io"],
        "languages": ["es"],
    }

    plan = build_query_plan(profile, cap)

    assert len(plan) <= cap
    assert len(plan) == len(set(plan))
    first_pass = plan[:12]
    assert any(query.startswith('"Demand Planner" Ciudad de México remote ') for query in first_pass)
    assert any(query.startswith('"Planeación de demanda" Ciudad de México remoto ') for query in first_pass)
    assert any(query.startswith("site:") for query in first_pass)


def test_sweep_uses_profile_specialties_when_no_search_template_specialties_exist():
    profile = _profile(
        ["Mechanical Design Engineer"], ["Germany"], specialties=["Sondermaschinenbau"],
    )
    profile["query_templates"] = {"regions": ["Bayern", "Deutschland"], "languages": ["de"]}

    assert any(
        query.startswith('"Sondermaschinenbau" Bayern ')
        for query in build_query_plan(profile, 40)[:12]
    )


@pytest.mark.parametrize(("regions", "primary"), [(["Berlin", "Spain"], "Berlin"), (["Bayern", "Spain"], "España")])
def test_sweep_uses_distinct_specialties_with_market_language(regions, primary):
    profile = _profile(["Mechanical Design Engineer", "Materials Engineer"], ["Germany", "Spain"])
    profile["query_templates"] = {"regions": regions, "specialties": ["Process automation", "Precision tooling"]}

    first_pass = build_query_plan(profile, 40)[:12]
    intent = "stellenangebote" if primary == "Berlin" else "empleo"

    assert any(query.startswith(f'"Process automation" {primary} ({intent} ') for query in first_pass)
    assert any(query.startswith(f'"Precision tooling" {primary} ({intent} ') for query in first_pass)
    assert not any('"Process automation" Berlin (empleo ' in query for query in first_pass)
    assert not any('"Process automation" Bayern (empleo ' in query for query in first_pass)
