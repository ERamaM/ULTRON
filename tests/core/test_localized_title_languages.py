"""Explicit localized titles are used in their own language only, and none is dropped for a multi-language profile."""

from __future__ import annotations

from ultron.core.discovery.localized_queries import localized_role_titles

PROFILE = {
    "query_templates": {"languages": ["en", "es", "pt"], "localized_titles": [
        "Customer Success Manager remoto", "Gestor de Cuentas", "Especialista en Atención al Cliente",
        "Gerente de Sucesso do Cliente"]},
    "criteria": {"target_titles": ["Customer Success Manager"]},
}


# Live (campaign E13): "Especialista en Atención al Cliente" was paired with Portuguese search words, and
# "Gestor de Cuentas", "Gerente de Sucesso do Cliente" and "Customer Success Manager remoto" were never used.
def test_each_localized_title_goes_to_its_language():
    titles = localized_role_titles(PROFILE, ("en", "es", "pt"))
    assert "Especialista en Atención al Cliente" in titles["es"]
    assert "Especialista en Atención al Cliente" not in titles["pt"]
    assert "Gestor de Cuentas" in titles["es"] and "Gerente de Sucesso do Cliente" in titles["pt"]
    assert "Customer Success Manager remoto" in titles["es"] and "Customer Success Manager remoto" in titles["pt"]


# Codex review of #171: "Experto en Ciberseguridad" (no known head) was read as French from "en" and dropped.
def test_a_spanish_title_with_a_shared_connector_is_kept_for_a_spanish_profile():
    from ultron.core.discovery.localized_queries import localized_role_titles

    profile = {"query_templates": {"localized_titles": ["Experto en Ciberseguridad"]}, "criteria": {}}
    assert localized_role_titles(profile, ("en", "es")).get("es") == ("Experto en Ciberseguridad",)
