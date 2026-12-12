import pytest

from ultron.core.rules.eligibility_evidence import applicant_residence_limits, eligibility_quotes
from ultron.core.rules.geo_eu import RESIDENCE_COUNTRIES
from ultron.core.rules.geography import COUNTRY_TERMS


def test_residence_adjectives_expand_to_locations_recognized_by_the_country_checker():
    assert set(RESIDENCE_COUNTRIES.values()) <= set(COUNTRY_TERMS)


@pytest.mark.parametrize(("place", "country"), [
    ("Australian", "australia"), ("Austrian", "austria"), ("Indian", "india"),
    ("Dutch", "netherlands"), ("American", "united states"), ("South African", "south africa"),
    ("Canadian", "canada"), ("French", "france"), ("German", "germany"), ("British", "united kingdom"),
    ("JAPANESE", "japan"), ("Irish", "ireland"), ("Spanish", "spain"), ("Mexican", "mexico"),
    ("permanent Brazilian", "brazil"), ("Australian or Irish", "australia or ireland"),
    ("Australian, Canadian and UK", "australia, canada and UK"), ("German-speaking", "German-speaking"),
    ("students from a French school", "students from a French school"), ("New Zealand", "New Zealand"),
    ("Latin American", "Latin American"), ("Canadian permanent", "canada"),
    ("French and German-speaking", "French and German-speaking"),
    ("Australian and New Zealand", "australia and New Zealand"),
])
def test_residence_adjectives_are_interpreted_only_as_whole_places(place, country):
    assert applicant_residence_limits([f"This role is open to {place} residents only."]) == [country]


@pytest.mark.parametrize("sentence", [
    "Candidates must reside in Germany.",
    "You must be based in Canada.",
    "You must be based in Canada to support our office in Germany.",
    "You are required to live in Australia.",
    "To qualify, you need to be located in Switzerland.",
    "Remote work is permitted only within Germany.",
    "We cannot sponsor work visas for this position.",
    "Visa sponsorship is not available.",
    "Applicants must already have the right to work in Germany.",
    "You must attend our London office three days a week.",
    "Candidates based in Spain are not eligible.",
    "This position is not open to candidates in Spain.",
    "Las personas candidatas deben residir en Alemania.",
    "La asistencia presencial a la oficina es obligatoria.",
    "Les candidats doivent résider en Allemagne.",
    "Le poste est hybride avec trois jours au bureau par semaine.",
    "Fully remote, but only from the European Union.",
    "Applicants are required to live in Spain.",
    "We cannot provide visa sponsorship for this vacancy.",
    "Eligible applicants must have an existing work permit.",
    "Employees are required to work from our offices twice per week.",
    "Remote work has no geographic restrictions.",
    "Location: applications limited to Canada.",
    "La empresa no ofrece patrocinio de visados.",
    "Solo se aceptan candidaturas residentes en Francia.",
    "Este puesto requiere trabajar presencialmente en Madrid.",
    "La présence au bureau est obligatoire deux jours par semaine.",
    "Nous n’acceptons pas les candidatures en dehors de France.",
    "Microsoft Office skills are required, and visa sponsorship is not available.",
])
def test_explicit_eligibility_keeps_the_complete_source_quote(sentence):
    assert eligibility_quotes([sentence], 650) == ([sentence], False)


@pytest.mark.parametrize("sentence", [
    "Maintain a hybrid cloud platform deployed around the globe.",
    "Analyze Microsoft Office document workflows.",
    "Create AI products for clients in Germany and Spain.",
    "We are a global technology company with a distributed architecture.",
    "Our customers are located in Germany and Spain.",
    "You must help clients based in Switzerland.",
    "You are not required to live in Australia.",
    "You must have proficiency in Microsoft Office.",
    "Work on a hybrid model ranking financial time series.",
    "Build a document classifier for work permit PDFs.",
    "Configure production data residency controls for cloud services.",
    "Team members collaborate with customers at their office.",
    "The role builds products for applicants across several market segments.",
    "Applications must meet the required customer security controls.",
])
def test_technical_lines_do_not_become_eligibility_quotes(sentence):
    assert eligibility_quotes([sentence], 650) == ([], False)


def test_quote_budget_reports_omission_without_splitting_or_duplicating():
    first = "Candidates must reside in Germany."
    second = "Visa sponsorship is not available."
    assert eligibility_quotes([first, first, second], len(first)) == ([first], True)


@pytest.mark.parametrize(("sentence", "expected"), [
    ("In Europe, we have a presence in Dublin, Germany, France, Spain and Italy currently.", True),
    ("And now we’re expanding to help millions more drivers in the UK and Spain.", True),
    ("Headquartered in Berlin, we serve customers worldwide.", True),
    ("Tenemos presencia en España, Portugal y México.", True),
    ("Unsere Standorte in Berlin und Wien wachsen.", True),
    ("You will join our offices in Madrid as we expand to Portugal.", False),
    ("This role can be based remotely anywhere in Spain.", False),
    ("Remote within the EU, Seville Spain.", False),
    ("Asistencia presencial en la oficina dos días por semana.", False),
])
def test_is_company_presence(sentence, expected):
    from ultron.core.rules.eligibility_evidence import is_company_presence

    assert is_company_presence(sentence) is expected


def test_drop_company_presence_keeps_the_job_sentences_and_lines():
    from ultron.core.rules.eligibility_evidence import drop_company_presence

    text = "Location: Dublin, Ireland\nBuild query engines. In Europe, we have a presence in Spain and Italy.\nHybrid."
    assert drop_company_presence(text) == "Location: Dublin, Ireland\nBuild query engines.\nHybrid."


@pytest.mark.parametrize("sentence", [
    "Headquartered in Berlin, employees can work remotely from anywhere in the EU.",
    "With offices in Lisbon, team members may be based anywhere in Europe.",
    "We have a presence in Spain and staff can work remotely from any EU country.",
])
def test_a_work_location_clause_keeps_a_company_presence_sentence(sentence):
    # Codex review of #266: the work-eligibility clause of such a sentence was dropped with the company background.
    from ultron.core.rules.eligibility_evidence import is_company_presence

    assert is_company_presence(sentence) is False
