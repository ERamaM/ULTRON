"""A Workday board found without a company is named after its site, or its tenant for a generic site."""

from __future__ import annotations

import pytest

from ultron.core.ats.registry import extract_seed_from_url


@pytest.mark.parametrize(("url", "company"), [
    ("https://sec.wd3.myworkdayjobs.com/pt-BR/Samsung_Careers/job/Lisbon/Designer_R1", "Samsung"),
    ("https://alliancewd.wd3.myworkdayjobs.com/pt-BR/renault-group-careers/job/a_R3", "Renault Group"),
    ("https://acme.wd5.myworkdayjobs.com/External/job/x_R4", "Acme"),
    # Codex review (PR #170): shared hosts carry the tenant in the path, so two employers keep distinct names.
    ("https://wd3.myworkdaysite.com/recruiting/acme/External/job/Berlin/SRE_R1", "Acme"),
    ("https://wd3.myworkdaysite.com/recruiting/globex/External/job/Berlin/SRE_R1", "Globex"),
])
def test_workday_seed_names(url, company):
    seed = extract_seed_from_url(url, "")
    assert seed is not None and seed.company == company
