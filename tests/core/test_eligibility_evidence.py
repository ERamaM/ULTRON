import pytest

from ultron.core.rules.eligibility_evidence import eligibility_quotes


@pytest.mark.parametrize("sentence", [
    "Candidates must reside in Germany.",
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
