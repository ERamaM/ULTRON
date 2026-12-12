from pathlib import Path

import pytest

from ultron.core.discovery.localized_queries import (
    infer_search_languages,
    localized_region_and_mode,
    localized_role_titles,
)
from ultron.core.discovery.query_plan import build_query_plan
from ultron.core.web_search.query_builder import build_queries


def profile(preferred, titles, **templates):
    return {"criteria": {"target_titles": titles, "location_scope": {"preferred": preferred}},
            "query_templates": templates}


def test_mixed_materials_queries():
    data = profile(["Spain", "Remote EU"], ["Product Development Engineer", "R&D Process Engineer"])
    for builder, cap in ((build_queries, 20), (build_query_plan, 40)):
        result = builder(data, cap)
        spanish = [q for q in result if "vacantes" in q]
        assert len(result) == len(set(result)) == cap
        assert .3 <= len(spanish) / cap <= .4
        assert any('"Ingeniero de Desarrollo de Producto" España' in query for query in spanish)
        assert any('"Ingeniero de Procesos I+D" España' in query for query in spanish)
        assert any(query.startswith("site:") for query in spanish)
        assert any("Product Development Engineer" in query for query in result)


def test_explicit_and_inferred_languages():
    data = profile(["Mexico", "Deutschland", "São Paulo"], ["Senior Financial Analyst"])
    assert infer_search_languages(data) == ("en", "es", "de", "pt")
    assert localized_role_titles(data, ("es",)) == {"es": ("Analista Financiero Senior",)}
    assert localized_region_and_mode("es", ["Remote Spain", "Mexico"], True) == (
        ("España", "México"), "remoto", "(empleo OR ofertas OR vacantes OR trabajo)"
    )
    data["query_templates"] = {"languages": ["fr"], "localized_titles": ["Contrôleur réglementaire"]}
    assert infer_search_languages(data) == ("en", "fr")
    assert any("Contrôleur réglementaire" in q for q in build_query_plan(data, 12)[:4])


def test_country_terms_are_bounded_and_unknown_roles_are_not_guessed():
    data = profile(["Remote Europe", "New Mexico"], ["Bespoke Workflow Wizard"])
    assert infer_search_languages(data) == ("en",)
    data = profile(["DACH"], ["Bespoke Workflow Wizard"])
    assert localized_role_titles(data, ("de",)) == {}
    assert build_query_plan(data, 12) == ['"Bespoke Workflow Wizard" DACH (jobs OR careers OR apply)']
    assert build_queries(data, 4, query="literal") == build_queries(profile(["DACH"], []), 4, query="literal")


def test_eu_only_plan_matches_legacy():
    data = profile(["Remote EU", "Remote Europe"], ["Product Development Engineer"], regions=["Remote EU"])
    assert build_query_plan(data, 40) == ['"Product Development Engineer" Remote EU (jobs OR careers OR apply)']
    assert infer_search_languages(data) == ("en",)



def test_pack_synonyms_match_only_the_requested_role():
    data = profile(["Barcelona"], ["Machine Learning Engineer"])
    data["criteria"]["vocabulary_packs"] = ["ai-ml"]
    titles = localized_role_titles(data, ("es",))["es"]
    assert titles[0] == "ingeniero de machine learning"
    assert "ingeniera de machine learning" in titles
    assert "ingeniero de ia" not in titles


def test_dach_healthcare_and_multimarket_queries_do_not_share_regions():
    data = profile(["Vienna", "France"], ["Clinical Nurse"])
    data["criteria"]["remote_policy"] = {"required": "full_remote"}
    plan = build_query_plan(data, 12)
    assert sum("stellenangebote" in q or "recrutement" in q for q in plan) == 4
    assert any("Pflegefachkraft" in q and "Wien remote" in q for q in plan)
    assert any("Infirmier" in q and "France télétravail" in q for q in plan)
    assert all("France" not in q for q in plan if "stellenangebote" in q)


def test_local_titles_without_a_translatable_english_role():
    data = profile(["Brazil"], ["Chief Trust Wizard"], localized_titles=["Responsável por confiança"])
    assert any("Responsável por confiança" in q for q in build_queries(data, 12))
    assert localized_role_titles(data, ("en", "pt")) == {"pt": ("Responsável por confiança",)}


@pytest.mark.parametrize("builder", [build_queries, build_query_plan])
def test_localized_budget_reaches_multiple_titles_and_secondary_markets(builder):
    data = profile(
        ["Spain", "Madrid", "Barcelona", "Valencia", "Galicia"],
        ["Full Stack Developer", "Python Developer", "Data Engineer"],
        languages=["es"],
        localized_titles=["Desarrollador Full Stack", "Desarrollador Python", "Ingeniero de Datos"],
    )

    queries = builder(data, 20)
    spanish = [query for query in queries if "vacantes" in query]

    assert len(queries) == len(set(queries)) == 20
    assert len(spanish) == 7
    assert spanish[0].startswith('"Desarrollador Full Stack" España ')
    assert any(query.startswith("site:") for query in spanish)
    assert any('"Desarrollador Python" España' in query for query in spanish)
    assert any('"Ingeniero de Datos" España' in query for query in spanish)
    assert any("Madrid" in query for query in spanish)


@pytest.mark.parametrize("builder", [build_queries, build_query_plan])
@pytest.mark.parametrize("cap, count", [(4, 0), (12, 1), (20, 2), (40, 2)])
def test_reserves_local_specialty_queries_without_requiring_the_title(builder, cap, count):
    data = profile(
        ["Spain"], ["Product Development Engineer", "Materials Engineer", "Process Engineer"],
        languages=["es"], specialties=["pol\u00edmeros", "envases"],
    )
    queries = builder(data, cap)
    local = [query for query in queries if "vacantes" in query]
    specialties = [query for query in local if query.startswith(('"pol\u00edmeros"', '"envases"'))]

    assert len(queries) == len(set(queries)) == cap
    assert len(local) == cap * 35 // 100
    assert len(specialties) == count
    assert all("Espa\u00f1a" in query for query in specialties)
    if count:
        assert specialties[0].startswith('"pol\u00edmeros"')
    assert any('"Ingeniero de Desarrollo de Producto"' in query for query in local)
    assert all("vacantes" not in q for q in build_queries(data, cap, query="explicit query"))


def test_quick_local_specialties_can_search_without_a_localized_title():
    data = profile(["Spain"], ["Bespoke Workflow Wizard"], languages=["es"], specialties=["pol\u00edmeros"])
    assert any(query.startswith('"pol\u00edmeros"') and "Espa\u00f1a" in query for query in build_queries(data, 20))


def _fixture_profile(slug: str) -> dict:
    import yaml

    path = Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / f"{slug}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_a_latam_plan_skips_european_ats_hosts_and_a_european_plan_keeps_them():
    from ultron.core.discovery.localized_queries import EUROPEAN_ATS_HOSTS
    from ultron.core.discovery.query_plan import build_query_plan

    latam = build_query_plan(_fixture_profile("backend-latam"), 120)
    hosts = {query.split()[0].removeprefix("site:") for query in latam if query.startswith("site:")}
    assert hosts and not hosts & EUROPEAN_ATS_HOSTS
    europe = build_query_plan(_fixture_profile("ai-ml-remote-eu"), 120)
    assert any(query.startswith(("site:jobs.personio", "site:factorial")) for query in europe)


def test_ats_site_scopes_name_the_hosts_where_postings_live():
    # Session ab-fin7: "site:personio.de" and "site:factorialhr.com" searched the vendors' own sites, while
    # postings live on "<board>.jobs.personio.de" and on Factorial careers sites such as "<board>.factorial.es".
    # The profile sets no site scopes of its own, so every scope comes from the built-in host list.
    plan = build_query_plan(_fixture_profile("finance-fpna-remote-eu"), 120)
    hosts = {query.split()[0].removeprefix("site:") for query in plan if query.startswith("site:")}
    assert len(plan) == 120
    assert not hosts & {"personio.de", "personio.com", "factorialhr.com"}
    assert {"jobs.personio.de", "jobs.personio.com"} <= hosts
    assert any(query.startswith("site:factorial.es ") and "España" in query for query in plan)


def test_the_work_mode_is_not_repeated_after_a_region_that_already_names_it():
    from ultron.core.discovery.localized_queries import phrase_query

    assert phrase_query("Senior Backend Engineer", "global remote", "remote", "(jobs)") == \
        '"Senior Backend Engineer" global remote (jobs)'
    assert phrase_query("Senior Backend Engineer", "Brasil", "remoto", "(vagas)") == '"Senior Backend Engineer" Brasil remoto (vagas)'


@pytest.mark.parametrize("build", [build_queries, build_query_plan])
def test_declared_roles_work_in_unmapped_markets_without_guessing_a_language(build):
    base = profile(["Tokyo"], ["Baker"])
    data = profile(["Tokyo"], ["Baker"], localized_titles=["パン職人", "  パン職人 ", "製パン技術者"])
    old = build(base, 20)
    plan = build(data, 20)
    assert [q for q in plan if q in old] == old and plan[0] == old[0]
    assert len(plan) <= 20
    assert sum('"パン職人" Tokyo' in q for q in plan[:4]) == 1
    assert sum('"製パン技術者" Tokyo' in q for q in plan) == 1
    assert infer_search_languages(data) == ("en",)
    assert build(data, 1) == build(base, 1)
    data["query_templates"]["languages"] = ["en"]
    assert build(data, 20) == old


@pytest.mark.parametrize("build", [build_queries, build_query_plan])
def test_declared_roles_cannot_inject_search_scope_or_replace_a_full_plan(build):
    markets = ["Seoul"]
    base = profile(markets, ["Baker"])
    for value in (["site:outside.example/jobs"], ["x" * 121], ['chef" OR "driver'], ["chef@example.org"]):
        assert build(profile(markets, ["Baker"], localized_titles=value), 20) == build(base, 20)
    many = [f"Pastry chef {i}" for i in range(20)]
    assert build(profile(markets, many, localized_titles=["제빵사"]), 4) == build(profile(markets, many), 4)


def test_an_explicit_quick_query_remains_an_override_in_unmapped_markets():
    data = profile(["Tokyo"], ["Baker"], localized_titles=["パン職人"])
    assert not any("パン職人" in q for q in build_queries(data, 20, query="Pastry Chef"))


@pytest.mark.parametrize("build", [build_queries, build_query_plan])
def test_local_role_can_replace_a_late_repeat_of_a_site_query(build):
    scopes = [f"portal{i}.example" for i in range(10)]
    data = profile(["Seoul"], ["Baker", "Pastry chef"], site_scopes=scopes)
    old = build(data, 12)
    data["query_templates"]["localized_titles"] = ["제빵사"]
    plan = build(data, 12)
    assert plan[0:2] == old[0:2]
    assert len(set(plan)) == len(old) == 12
    assert '"제빵사" Seoul' in plan[:4]
    lost, = set(old) - set(plan)
    assert lost.startswith("site:") and any(q.endswith(lost.partition(" ")[2]) for q in plan if q.startswith("site:"))


def test_profile_terms_are_bounded_and_do_not_create_empty_or_duplicate_slots():
    from ultron.core.discovery.localized_queries import explicit_local_titles

    titles = ["  ＳＩＴＥ：invalid.example", "Baker", "A", "工人", "bakER", "ＷＷＷ．invalid", "ソフト\n次", "A" * 122]
    data = profile(["Tokyo"], ["Baker"], localized_titles=titles)
    assert explicit_local_titles(data) == ("Baker", "工人")
    assert build_query_plan(data, 20) == [*build_query_plan(profile(["Tokyo"], ["Baker"]), 20), '"工人" Tokyo']
    data["query_templates"]["localized_titles"] = "driver"
    assert explicit_local_titles(data) == ()
