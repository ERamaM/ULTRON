from datetime import date

import pytest

from ultron.core.extractors.base import parse_generic, posting_places
from ultron.core.extractors.notice import approval, current_approval, notice_job
from ultron.core.models import CandidateUrl, JobRawPage

TODAY = date(2026, 12, 12)
HOW = "Presentar la solicitud en el formulario de la empresa."
TITLE = "Especialista en redes"
COMPANY = "Bruma"
URL = "https://bruma.example/vacantes/redes.pdf"


def _evidence(end):
    return {"deadline_quote": f"Fin del plazo de solicitud {end}", "application_quote": HOW}


def _entry(end="2027-01-17"):
    body = f"{COMPANY}\n{TITLE}\nLocation: Alicante\n{_evidence(end)['deadline_quote']}\n{HOW}"
    return {"identity_key": "id", "job": {"apply_url": URL, "body_text": body}}


@pytest.mark.parametrize("end", ["2027-01-17", "17.01.2027", "01/17/2027", "2027/1/17"])
def test_explicit_numeric_deadline_and_application_are_bound_to_what_was_read(end):
    entry = _entry(end)
    proof = approval(entry, _evidence(end), today=TODAY)
    assert proof["deadline"] == "2027-01-17"
    assert current_approval(entry, proof, today=TODAY)
    assert not current_approval(entry, proof, today=date(2027, 1, 17))
    assert not current_approval(entry, {**proof, "deadline": "2027-01-18"}, today=TODAY)
    assert not current_approval({**entry, "identity_key": "other"}, proof, today=TODAY)
    assert not current_approval(entry, None, today=TODAY)
    entry["job"]["body_text"] += "\nPosting withdrawn."
    assert not current_approval(entry, proof, today=TODAY)


@pytest.mark.parametrize("date_text", [
    "2026-12-11", "2026-12-12", "11/12/2027", "02/30/2027", "13/13/2027", "2027-02-29", "2027-12/31",
    "between 2027-01-02 and 2027-01-12", "21001-11-17", "2027-12-317", "21-12-18", "2027-01-17-12",
])
def test_ambiguous_stale_or_invalid_deadline_does_not_confirm_a_notice(date_text):
    assert not approval(_entry(date_text), _evidence(date_text), today=TODAY)


@pytest.mark.parametrize("proof", [
    False, {}, {"deadline_quote": "2027-01-17", "application_quote": HOW},
    {"deadline_quote": HOW, "application_quote": HOW},
    {"deadline_quote": _evidence("2027-01-17")["deadline_quote"], "application_quote": 1},
    {**_evidence("2027-01-17"), "application_quote": "x" * 300}, _evidence("2027-01-16"),
])
def test_agent_must_cite_context_and_instructions_present_in_the_notice(proof):
    assert not approval(_entry(), proof, today=TODAY)


def test_fields_must_appear_in_the_actual_text_as_whole_terms():
    doc = _entry()["job"]["body_text"]
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE, company_hint=COMPANY)
    job = notice_job(link, doc, today=TODAY)
    assert job.apply_url == URL and job.title == TITLE and job.company == COMPANY
    assert "Alicante" in job.location
    assert not job.apply_available and not job.posting_date_verified
    for altered in (doc.replace(TITLE, TITLE + "abc"), doc.replace(COMPANY, "x" + COMPANY)):
        assert notice_job(link, altered, today=TODAY) is None


@pytest.mark.parametrize("how", [
    "Applications close on 2095-10-25", "Applications close", "Timber", "Senior ML Engineer", "Remote - Spain",
])
def test_one_sentence_or_an_identity_field_cannot_also_prove_how_to_apply(how):
    end = "Applications close on 2095-10-25."
    entry = {
        "identity_key": "id",
        "job": {"title": "Senior ML Engineer", "company": "Timber", "location": "Remote - Spain",
                "body_text": "Timber\nSenior ML Engineer\nRemote - Spain\n" + end},
    }
    assert not approval(entry, {"deadline_quote": end, "application_quote": how}, today=TODAY)


def test_an_event_date_is_not_itself_a_closing_date():
    entry = {"identity_key": "id", "job": {"body_text": "Contract starts on 2095-10-25.\n" + HOW}}
    assert not approval(entry, {"deadline_quote": "Contract starts on 2095-10-25.", "application_quote": HOW}, today=TODAY)


@pytest.mark.parametrize(("suffix", "field"), [
    (" (Alicante)", ""), (" - AA-1234", "Ref. AA-1234"), ("", ""),
])
def test_use_only_the_posted_headline_with_separate_evidence_for_search_decorations(suffix, field):
    doc = _entry()["job"]["body_text"].replace(COMPANY, f"{COMPANY}\n{field}")
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE + suffix, company_hint=COMPANY)
    job = notice_job(link, doc, today=TODAY)
    assert job.title == TITLE


@pytest.mark.parametrize(("suffix", "heading", "body"), [
    (" - AA-328", TITLE, "Ref. AA-1234"), (" (trainee)", TITLE, "Supervise the trainee"),
    (" (Boston)", TITLE, ""), ("", "Team Lead", "Support our " + TITLE),
    ("", "Team Lead", "\n" * 20 + TITLE), ("", "Junior " + TITLE, ""),
])
def test_never_infer_the_title_from_a_body_mention_or_strip_an_unconfirmed_qualifier(suffix, heading, body):
    doc = _entry()["job"]["body_text"].replace(TITLE, heading) + "\n" + body
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE + suffix, company_hint=COMPANY)
    assert notice_job(link, doc, today=TODAY) is None


def test_a_date_and_a_reference_do_not_hide_a_unicode_location():
    doc = _entry()["job"]["body_text"].replace(COMPANY, f"{COMPANY}\n2022-01-03 / EU-2345")
    doc = doc.replace("Location: Alicante", "Arbeitsort - Wien, Österreich\nEU-2345\n[contact] include EU-2345.")
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE + " (Wien)", company_hint=COMPANY)
    job = notice_job(link, doc, today=TODAY)
    assert "Wien, Österreich" in job.location


@pytest.mark.parametrize(("html", "place"), [
    ("<p>Paris, 75001, FR</p>", "Paris, 75001, FR"),
    ("<p>Ventas, Área comercial</p><p>Valencia, Spain</p>", "Valencia, Spain"),
])
def test_plain_text_fallback_does_not_change_html_places(html, place):
    url = "https://bruma.example/vacantes/redes"
    page = JobRawPage(url=url, final_url=url, html=f"<h1>Senior ML Engineer</h1>{html}", status_code=200)
    assert parse_generic(page).location == place


def test_a_separate_unit_is_retained_and_the_document_is_never_parsed_as_markup():
    doc = _entry()["job"]["body_text"].replace(TITLE, TITLE + "\nSección A")
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE + " / Sección A", company_hint=COMPANY)
    job = notice_job(link, doc, today=TODAY)
    assert job.title == link.hit_title
    assert posting_places(["Location: Madrid, ES", "Remote"])[0] == "Location: Madrid, ES"


def test_a_partial_date_inside_a_malformed_calendar_date_is_insufficient():
    entry = _entry("2027-01-1700")
    assert not approval(entry, _evidence("2027-01-17"), today=TODAY)
    entry["job"]["body_text"] += "\n2027-01-17"
    assert not approval(entry, _evidence("2027-01-17"), today=TODAY)


def test_a_shorter_quote_cannot_turn_a_start_date_into_a_deadline():
    entry = _entry()
    entry["job"]["body_text"] = "Applications close on 2022-10-01.\nContract start date: 2095-10-25.\n" + HOW
    evidence = {"deadline_quote": "date: 2095-10-25.", "application_quote": HOW}
    assert not approval(entry, evidence, today=TODAY)


@pytest.mark.parametrize("title", [TITLE + " (", TITLE + " ()"])
def test_empty_search_decorations_are_not_roles(title):
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=title, company_hint=COMPANY)
    assert notice_job(link, _entry()["job"]["body_text"], today=TODAY) is None


def test_a_wrapped_qualification_is_only_printed_once():
    doc = _entry()["job"]["body_text"].replace(TITLE, TITLE + "\nJunior")
    link = CandidateUrl(query_id="q", query="", source_url=URL, normalized_url=URL, domain="bruma.example",
                        hit_title=TITLE + " / Junior", company_hint=COMPANY)
    assert notice_job(link, doc, today=TODAY).title == TITLE + " Junior"


@pytest.mark.parametrize(("heading", "application", "separate"), [
    ("Ref. RH-125", "Identificador RH-125", True),
    ("Ref. RH-125", "Identificador RH-126", False),
    ("Ref. RH-125", "Identificadores RH-125 y HR-129", False),
    ("Ref. RH-125", "Identificador RH-125-3", False),
    ("", "Identificador RH-125", False),
    ("", "Identificador HR-125 y ref. HR-125", False),
    ("Ref. RH-125", "Identificador RH-1256", False),
    ("Oferta 2030-01-25", "Identificador 2030-01-25", False),
])
def test_identify_only_a_single_reference_repeated_in_the_header_and_application(heading, application, separate):
    entry = _entry()
    how = f"{HOW} {application}."
    entry["job"]["body_text"] = heading + "\n" + entry["job"]["body_text"].replace(HOW, how)
    options = {**_evidence("2027-01-17"), "application_quote": how, "opening_reference": "RH-125"}
    proof = approval(entry, options, today=TODAY)
    assert bool(proof.get("reference")) == separate
    assert current_approval(entry, proof, today=TODAY)
    assert not current_approval(entry, {**proof, "reference": "new"}, today=TODAY)


@pytest.mark.parametrize(("code", "confirm", "distinct"), [
    ("K-2024", False, False), ("SC5100", True, True), ("HR_NL_251", True, True), ("RF-19", True, True),
    ("ZX/11/24", True, True), ("2028-08-25", True, False), ("ABC", True, False), ("1", True, False),
])
def test_only_the_reviewers_confirmed_vacancy_reference_can_set_an_opening_apart(code, confirm, distinct):
    entry = _entry()
    how = f"{HOW} Anote {code}."
    entry["job"]["body_text"] = f"Vacante {code}\n" + entry["job"]["body_text"].replace(HOW, how)
    evidence = {**_evidence("2027-01-17"), "application_quote": how}
    if confirm:
        evidence["opening_reference"] = code
    proof = approval(entry, evidence, today=TODAY)
    assert bool(proof["reference"]) == distinct
    assert proof["reference"] != code


@pytest.mark.parametrize("reference", [None, True, 123, [], {}, "RH-126", "RH-125 /", "RH-125 " * 100])
def test_a_mistyped_opening_reference_cannot_silently_create_another_vacancy(reference):
    entry = _entry()
    how = f"{HOW} Anote RH-125."
    entry["job"]["body_text"] = "RH-125\n" + entry["job"]["body_text"].replace(HOW, how)
    proof = approval(entry, {**_evidence("2027-01-17"), "application_quote": how,
                             "opening_reference": reference}, today=TODAY)
    assert not proof["reference"]


@pytest.mark.parametrize("heading", [
    "Application form ID", "Código de impresión", "Numéro du document",
    "Formularnummer", "Número do formulário", "Codice di stampa",
])
def test_even_an_explicit_declaration_cannot_identify_a_form_or_edition_as_a_vacancy(heading):
    entry = _entry()
    how = f"{HOW} Anote ZX-400."
    entry["job"]["body_text"] = f"{heading}: ZX-400\n" + entry["job"]["body_text"].replace(HOW, how)
    proof = approval(entry, {**_evidence("2027-01-17"), "application_quote": how,
                             "opening_reference": "ZX-400"}, today=TODAY)
    assert proof["reference"] == ""
    assert current_approval(entry, proof, today=TODAY)


@pytest.mark.parametrize("label", [
    "First day at work", "Fecha de inicio", "Prise de poste", "Vertragsbeginn", "Data de início", "Data di inizio",
])
def test_no_start_date_replaces_the_required_closing_date(label):
    entry = _entry()
    how = _evidence("2027-01-17")
    entry["job"]["body_text"] = f"{label} 2027-01-17\n" + HOW
    assert not approval(entry, {**how, "deadline_quote": f"{label} 2027-01-17"}, today=TODAY)
