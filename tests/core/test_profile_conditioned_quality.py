"""Profile-conditioned quality rules (owner request of 2026-11-20).

Each rule only applies when the profile asks for it: the role family comes from the profile's
``role_focus_terms``/``target_titles``, the student levels from ``seniority.excluded_terms``, the
country restriction from the countries named in ``location_scope.preferred``.
"""

from __future__ import annotations

import pytest

from ultron.core.decision.unit import characterize_job, load_allowed_domains
from ultron.core.models import ExtractedJob
from ultron.core.rules.geography import other_country_restriction, profile_home_places
from ultron.core.rules.role_matching import _title_has_family_noun, is_allowed_family, role_family_nouns
from ultron.core.rules.title_synonyms import normalize_role_title


def _analyst_profile(**seniority) -> dict:
    return {
        "slug": "analyst",
        "criteria": {
            "role_focus_terms": ["data analyst", "bi analyst"],
            "target_titles": ["Data Analyst", "Senior Data Analyst"],
            "seniority": {"required": False, **seniority},
            "remote_policy": {"required": "full_remote"},
            "location_scope": {"preferred": ["Remote LATAM", "Brazil"], "eligibility_terms": ["latam", "brazil"]},
            "role_signal_terms": ["sql", "dashboards", "reporting"],
        },
    }


def _job(title: str, *, location: str = "Brazil", remote: str = "Remote - Brazil", body: str = "") -> ExtractedJob:
    return ExtractedJob(
        title=title, company="Synthetic Employer", domain="jobs.example.test",
        apply_url="https://jobs.example.test/case", location=location, remote_text=remote,
        body_text=(body or "Write SQL and build dashboards and reporting.") + " Applications are open.",
        apply_available=True, is_open_hint=True,
    )


def _outcome(job: ExtractedJob, profile: dict) -> str:
    result = characterize_job(job, profile, load_allowed_domains(), allow_outside_ats_allowlist=True)
    return result["pipeline_characterization"]["outcome"]

DATA_ANALYST_TERMS = ["data analyst", "bi analyst", "product analyst", "Senior Data Analyst"]
NURSE_TERMS = ["registered nurse", "staff nurse", "clinical nurse", "Clinical Nurse Specialist"]
ANALYST_SIGNALS = ["sql", "dashboards", "reporting", "analytics"]
NURSE_SIGNALS = ["nursing", "patient care", "ward", "clinical"]


# --- (b) a title with no family term does not pass on signal terms alone --------------------------


def test_a_level_word_shared_with_target_titles_is_not_a_family_term():
    body = "Build product features in Python and React. Write SQL, maintain dashboards and reporting."
    assert not is_allowed_family("Senior Fullstack Engineer", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)
    assert not is_allowed_family("Senior Product Designer", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)


def test_a_qualifier_shared_with_a_role_term_is_not_a_family_term():
    body = "Lead engineers building clinical software used on nursing wards for patient care."
    assert not is_allowed_family("Engineering Lead, Clinical Operations", body, NURSE_TERMS, NURSE_SIGNALS)


def test_a_bridge_title_outside_the_profile_family_needs_a_family_term():
    body = "Build pipelines that feed Looker dashboards; SQL and dbt; reporting reliability."
    assert not is_allowed_family("Senior Data Engineer", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)


def test_a_signal_term_in_a_bridge_title_does_not_pass_an_off_family_title():
    body = "Build the services behind SQL dashboards and reporting."
    title = "Senior Software Engineer, Analytics Platform"
    assert not is_allowed_family(title, body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)


def test_the_family_noun_of_a_spanish_term_is_the_role_not_its_field():
    assert role_family_nouns(["ingeniero de software", "cientifico de datos"]) == {"ingeniero", "cientifico"}
    assert role_family_nouns(["Occupational Therapist - Graduate Program"]) == {"therapist", "program"}


def test_the_spanish_title_of_the_profile_role_matches_and_its_field_does_not():
    body = "Crear tableros en Looker y consultas SQL para el equipo de producto."
    assert is_allowed_family("Analista de Datos Senior", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)
    assert not is_allowed_family("Ingeniero de Datos Senior", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)


def test_titles_with_the_family_noun_still_pass_on_signal_terms():
    body = "Write SQL, build Looker dashboards and recurring reporting."
    assert is_allowed_family("Senior Analyst, Growth", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)
    assert is_allowed_family("Senior Data Analyst", body, DATA_ANALYST_TERMS, ANALYST_SIGNALS)
    assert is_allowed_family("Nurse, Surgical Ward", "Patient care on the ward.", NURSE_TERMS, NURSE_SIGNALS)


# --- (e) student and intern levels, when the profile excludes them ---------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Working Student Data Analyst (f/m/d)",
        "Werkstudent:in Data Analyst",
        "Werkstudentin Data Analyst",
        "Data Analyst Praktikum",
        "Data Analyst Trainee",
        "Stage - Data Analyst",
        "Stage en analyse de données (Data Analyst)",
        "Stage: Data Analyst",
        "Stagiaire Data Analyst",
        "Becario Data Analyst",
        "Data Analyst Apprentice",
    ],
)
def test_student_levels_are_discarded_when_the_profile_excludes_interns(title):
    assert _outcome(_job(title), _analyst_profile(excluded_terms=["intern"])) == "discard"


@pytest.mark.parametrize("title", ["Working Student Data Analyst", "Data Analyst Trainee"])
def test_student_levels_stay_when_the_profile_does_not_exclude_them(title):
    assert _outcome(_job(title), _analyst_profile()) == "keep"
    assert _outcome(_job(title), _analyst_profile(excluded_terms=["junior"])) == "keep"


@pytest.mark.parametrize("title", ["Senior Data Analyst, Student Success", "Data Analyst, Early Stage Ventures"])
def test_student_words_that_do_not_name_a_level_are_kept(title):
    assert _outcome(_job(title), _analyst_profile(excluded_terms=["intern"])) == "keep"

# --- (c) a posting limited to one country outside the profile's home places -----------------------

SPAIN_EU = {"location_scope": {"preferred": ["Spain", "Remote EU", "Remote Europe"]}}
IRELAND = {"location_scope": {"preferred": ["Ireland", "Dublin", "Cork"]}}
LATAM = {"location_scope": {"preferred": ["Remote LATAM", "Brazil", "Mexico"]}}
EU_ONLY = {"location_scope": {"preferred": ["Remote EU", "Remote Europe"]}}


@pytest.mark.parametrize(
    "criteria, location, remote, country",
    [
        (SPAIN_EU, "Netherlands", "Remote - Netherlands", "netherlands"),
        (SPAIN_EU, "Germany", "Remote across Germany", "germany"),
        (SPAIN_EU, "Warsaw, Poland", "Remote (Poland)", "poland"),
        (IRELAND, "Madrid, Spain", "On-site", "spain"),
        (LATAM, "Toronto, Canada", "Remote (Canada)", "canada"),
        (LATAM, "Spain", "Remote - Spain", "spain"),
        # Campaign E06: an on-site job in a major foreign city that names no country is limited to that country.
        (SPAIN_EU, "Paris", "On-site", "france"),
    ],
)
def test_a_posting_limited_to_another_country_is_flagged(criteria, location, remote, country):
    assert other_country_restriction(location, remote, criteria, remote_job="remote" in remote.lower()) == country


@pytest.mark.parametrize(
    "criteria, location, remote",
    [
        (SPAIN_EU, "Madrid, Spain", "Remote within Spain"),
        (SPAIN_EU, "Germany, Spain or Portugal", "Remote in Germany, Spain or Portugal"),
        (SPAIN_EU, "Remote EU", "Remote EU (Germany preferred)"),
        (SPAIN_EU, "Worldwide", "Remote worldwide"),
        (IRELAND, "Dublin, Ireland", "On-site"),
        (LATAM, "Lima, Peru", "Fully remote within Latin America"),
        (EU_ONLY, "Germany", "Remote across Germany"),
    ],
)
def test_home_places_regions_and_profiles_without_a_home_are_not_flagged(criteria, location, remote):
    assert other_country_restriction(location, remote, criteria) is None


def test_home_places_are_the_single_places_of_the_profile():
    assert profile_home_places(LATAM) == ("brazil", "mexico")
    assert profile_home_places(EU_ONLY) == ()
    assert "madrid" in profile_home_places(SPAIN_EU)

@pytest.mark.parametrize(
    "criteria, location, remote",
    [
        ({"location_scope": {"preferred": ["Brazil"]}}, "Sao Paulo, Brasil", "Remote - Brasil"),
        ({"location_scope": {"preferred": ["United Kingdom"]}}, "London", "Remote UK"),
        ({"location_scope": {"preferred": ["Remote US", "Texas"]}}, "Austin, TX, United States", "Remote"),
        ({"location_scope": {"preferred": ["Dublin"]}}, "Cork, Ireland", "On-site"),
        ({"location_scope": {"preferred": ["Spain"], "eligibility_terms": ["portugal"]}}, "Lisbon, Portugal",
         "Remote - Portugal"),
    ],
)
def test_other_spellings_of_the_home_country_and_city_only_profiles_are_not_flagged(criteria, location, remote):
    assert other_country_restriction(location, remote, criteria) is None

def _stage_profile(**criteria) -> dict:
    profile = _analyst_profile(excluded_terms=["intern"])
    profile["criteria"].update(criteria)
    return profile


@pytest.mark.parametrize(
    "title",
    ["Stage Manager", "Stage Technician", "Stage Hand", "Stage Designer", "Backstage Coordinator"],
)
def test_english_stage_occupations_are_not_internships(title):
    profile = _stage_profile(
        role_focus_terms=["stage manager", "stage technician", "stage hand", "stage designer", "backstage coordinator"],
        target_titles=[title], role_signal_terms=["theatre", "productions"],
    )
    job = _job(title, body="Run theatre productions and rehearsals.")
    assert _outcome(job, profile) == "keep"


def test_a_stage_role_term_of_the_profile_is_never_read_as_an_internship():
    profile = _stage_profile(role_focus_terms=["stage manager"], target_titles=["Stage Manager"],
                             role_signal_terms=["theatre"])
    assert _outcome(_job("Stage Manager - Touring", body="Theatre tours."), profile) == "keep"

# --- review round 3: conservative edges ---------------------------------------------------------


def test_body_evidence_of_a_home_place_or_a_wide_region_is_not_a_country_restriction():
    body = "Candidates can work remotely from anywhere in Spain."
    assert other_country_restriction("Berlin, Germany", "Fully remote", SPAIN_EU, body) is None
    assert other_country_restriction("Berlin, Germany", "Fully remote", SPAIN_EU, "Work from anywhere.") is None
    assert other_country_restriction("Germany", "Remote", SPAIN_EU, "Hiring across the EU.") is None
    # "anywhere in <another country>" is still a restriction
    body = "Work remotely from anywhere in the Netherlands."
    assert other_country_restriction("Netherlands", "Remote - Netherlands", SPAIN_EU, body) == "netherlands"


@pytest.mark.parametrize(
    "title",
    ["Internship Coordinator", "Senior Apprenticeship Programme Manager", "Apprenticeship Recruiter",
     "Trainee Program Lead", "Internship Program - Coordinator", "Internship Programme \u2013 Manager"],
)
def test_a_programme_role_is_not_an_intern_level(title):
    profile = _stage_profile(role_focus_terms=["coordinator", "manager", "recruiter", "lead"],
                             target_titles=[title], role_signal_terms=["programme", "program", "hiring"])
    assert _outcome(_job(title, body="Run the early-careers programme and hiring."), profile) == "keep"


@pytest.mark.parametrize("title", [
    "Software Engineering Internship Program",
    "Data Science Internship Program - Summer 2026",
    "Internship Programme (Finance)",
])
def test_an_internship_programme_without_an_operator_role_is_a_student_level(title):
    from ultron.core.rules.seniority_levels import names_excluded_student_level

    assert names_excluded_student_level(title, ("intern", "junior"))


def test_a_profile_role_term_with_a_student_word_is_never_an_intern_level():
    profile = _stage_profile(role_focus_terms=["internship advisor"], target_titles=["Internship Advisor"],
                             role_signal_terms=["students"])
    assert _outcome(_job("Internship Advisor", body="Advise students."), profile) == "keep"


def test_numeric_grades_are_stripped_from_family_nouns():
    assert role_family_nouns(["Software Engineer 2", "Engineer 3", "Data Analyst L4", "Analyst Level 2"]) == {
        "engineer", "analyst"}
    body = "Build backend services and APIs in Python."
    assert is_allowed_family("Software Engineer II", body, ["Software Engineer 2"], ["backend", "python"])


def test_without_derivable_family_nouns_the_family_noun_rule_does_not_apply():
    assert role_family_nouns(["QA", "L4"]) == set()
    body = "Own QA automation and testing for the platform."
    assert is_allowed_family("Senior Software Engineer", body, ["QA", "L4"], ["qa", "testing", "automation"])

@pytest.mark.parametrize(
    "terms, title",
    [
        (["ingeniero de software"], "Ingeniera de Software Senior"),
        (["ingeniero de software"], "Ingeniero/a de Software"),
        (["desarrollador backend"], "Desarrolladora Backend (m/f/d)"),
        (["programador"], "Programadora Senior"),
        (["enfermero"], "Enfermera de Quirófano"),
        (["diseñador de producto"], "Diseñadora de Producto"),
        (["Diseñador UX"], "Disenador UX Senior"),
        (["Softwareentwickler"], "Softwareentwicklerin (m/w/d)"),
        (["Entwickler"], "Entwickler:in Backend"),
        (["Ingenieur"], "Ingenieurin Software"),
        (["développeur"], "Développeuse Full Stack"),
        (["infirmier"], "Infirmière de bloc"),
        (["analista de datos"], "Analistas de Datos"),
        (["registered nurse"], "Nurses, Surgical Ward"),
        (["sviluppatore"], "Sviluppatrice Software"),
        (["director"], "Directrice financière"), (["directeur"], "Director Financiero"),
        (["engenheiro de software"], "Engenheira de Software"),
        (["desenvolvedor"], "Desenvolvedora Pleno"),
    ],
)
def test_gender_and_plural_forms_of_a_family_noun_name_the_family(terms, title):
    assert _title_has_family_noun(normalize_role_title(title.lower()), role_family_nouns(terms))

@pytest.mark.parametrize(
    "terms, title",
    [(["data analyst"], "Nursery Teacher"), (["registered nurse"], "Senior Data Analyst"),
     (["Diseñador UX"], "Senior Backend Engineer"), (["ingeniero de software"], "Product Manager")],
)
def test_gender_forms_do_not_widen_the_family_to_other_nouns(terms, title):
    assert not _title_has_family_noun(normalize_role_title(title.lower()), role_family_nouns(terms))

@pytest.mark.parametrize(
    "terms, title",
    [
        (["Software Architekt"], "Software Architekten (m/w/d)"),
        (["Senior Actuary"], "Senior Actuaries"),
        (["Analyst"], "Analysten Team Lead"),
    ],
)
def test_irregular_and_german_plurals_name_the_family(terms, title):
    # PR #59 review: the family-noun gate must not reject a plural form of the profile's own noun.
    assert _title_has_family_noun(normalize_role_title(title.lower()), role_family_nouns(terms))


def test_a_german_plural_title_keeps_its_body_evidence():
    body = "Backend services in Python."
    assert is_allowed_family("Software Architekten (m/w/d)", body, ["Software Architekt"], ["backend", "python"])


@pytest.mark.parametrize(
    "title",
    ["Working Student Data Analyst - Reporting Specialist", "Trainee Data Analyst / Reporting Specialist",
     "Internship Data Analyst - Team Lead Support", "Trainee Manager"],
)
def test_student_level_titles_with_ordinary_role_nouns_stay_student_levels(title):
    # PR #59 review: the programme exception applies only when the role directly follows the programme word.
    profile = _stage_profile(role_focus_terms=["data analyst", "manager"], target_titles=["Data Analyst"],
                             role_signal_terms=["sql", "dashboards"])
    assert _outcome(_job(title, body="Build SQL dashboards and reporting."), profile) != "keep"


@pytest.mark.parametrize(("location", "criteria", "limited"), [
    # Campaign C20: a region outside Europe does not open a posting to a European home.
    ("LatAm, North Macedonia, Portugal, Serbia", SPAIN_EU, "north macedonia"),
    ("APAC; Poland", SPAIN_EU, "poland"),
    ("LatAm, Spain", SPAIN_EU, None),  # names the home
    ("Remote EMEA, LatAm, Poland", SPAIN_EU, None),  # one region may hold the home
    # A home outside Europe: the region may hold it, so nothing is limited.
    ("LatAm, Portugal", {"location_scope": {"preferred": ["Brazil", "Remote LATAM"]}}, None),
    # Codex review of #200: a home city outside Europe next to a European country keeps the region's exemption.
    ("LATAM, Portugal", {"location_scope": {"preferred": ["Spain", "São Paulo"]}}, None),
    ("LatAm, Portugal", {"location_scope": {"preferred": ["Spain", "Madrid"]}}, "portugal"),
])
def test_a_region_outside_europe_does_not_lift_the_limit_for_a_european_home(location, criteria, limited):
    assert other_country_restriction(location, "Remote", criteria, "", remote_job=False) == limited


@pytest.mark.parametrize(("body", "limited"), [
    # Campaign C20: a remote role listing four countries whose body opens it to any place.
    ("Location\nThis role is remote and can be executed globally.", None),
    ("We hire globally and you can work from anywhere.", None),
    # "globally" describing the company or the duties, not where people work, does not open the posting.
    ("We operate globally with offices in many cities.", "bulgaria"),
    ("This role supports customers globally.", "bulgaria"),  # Codex review of #198
    ("Our customers are located globally.", "bulgaria"),
    ("Our offices are located globally.", "bulgaria"),
    ("Our teams work globally across time zones.", "bulgaria"),
    ("You can be based globally, wherever you do your best work.", None),
])
def test_globally_opens_a_remote_posting_only_about_where_people_work(body, limited):
    location = "United Kingdom; United States; Poland; Bulgaria"
    assert other_country_restriction(location, "Remote", SPAIN_EU, body, remote_job=True) == limited


def test_globally_scoped_duties_keep_a_us_only_posting_limited():
    # Codex review of #198: duties done "globally" say nothing about where the person may work.
    from ultron.core.rules.geography import fields_limited_outside_europe
    for body in ("This role supports customers globally.", "Our customers are located globally.",
                 "Our offices are located globally."):
        assert other_country_restriction("Remote - US", "Remote", SPAIN_EU, body, remote_job=True) == "united states"
        assert fields_limited_outside_europe("Remote - US", "Remote", body) is True
