"""Spanish and Portuguese work-mode labels in a body count as hybrid or on-site work (session ab-bk1)."""

from __future__ import annotations

import pytest

from ultron.core.rules.hard_filters import is_full_remote_only

INTRO = "Somos la plataforma de trabajo remoto más grande de Latinoamérica. Buscamos backend senior.\n"


@pytest.mark.parametrize("line", [
    "Modalidad: Híbrida",
    "La posición ofrece modalidad híbrida en Ciudad de México.",
    "Modalidad de trabajo: presencial",
    "Modelo de trabalho híbrido em São Paulo.",
    "Modalidade: presencial",
    "Regime híbrido, três dias no escritório.",
    "Trabajo 100% presencial en Bogotá.",
])
def test_romance_hybrid_or_onsite_labels_conflict_with_remote(line):
    assert not is_full_remote_only("", INTRO + line)


@pytest.mark.parametrize("line", [
    "Modalidad remota desde cualquier país de LATAM.",
    "En caso de requerir modalidad híbrida o presencial, serás informado desde la primera sesión.",
    "Trabajo remoto/Home office.",
])
def test_remote_or_conditional_romance_labels_stay_remote(line):
    assert is_full_remote_only("", INTRO + line)


@pytest.mark.parametrize("line", [
    "100% remoto, sin trabajo presencial.",
    "Modalidad: remota o híbrida, a elección.",
    "Formato híbrido o remoto según prefieras.",
    "O trabalho não é presencial.",
    "Modalidad: híbrida o remota, como prefieras.",
])
def test_negated_or_optional_romance_labels_stay_remote(line):
    assert is_full_remote_only("", INTRO + line)
