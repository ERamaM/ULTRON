"""Regression tests for PDF font names and scanned PDFs in the ATS audit."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ultron.cv import ats as cv_ats
from ultron.cv.ats_format import _has_safe_font

FIXTURES = Path(__file__).parent / "fixtures" / "cv"


@pytest.mark.parametrize(
    "fonts",
    [
        ["TimesNewRomanPSMT", "TimesNewRomanPS-BoldMT"],
        ["LiberationSans", "LiberationSans-Bold"],
        ["ArialMT"],
        ["SegoeUI"],
        ["ABCDEF+Calibri-Bold"],
        ["Times New Roman"],
        ["Calibri, Bold"],
    ],
)
def test_postscript_names_of_safe_fonts_are_recognized(fonts: list[str]) -> None:
    assert _has_safe_font(fonts)


@pytest.mark.parametrize("fonts", [["ComicSansMS"], ["CMR10"], []])
def test_other_fonts_are_not_safe(fonts: list[str]) -> None:
    assert not _has_safe_font(fonts)


def test_pdf_without_text_layer_gets_scanned_finding(tmp_path: Path) -> None:
    source = tmp_path / "scanned.pdf"
    shutil.copyfile(FIXTURES / "blank.pdf", source)
    payload = cv_ats.audit_cv(source, fetch=False, write_report=False)
    ids = {item["id"] for item in payload["findings"]}
    assert "scanned_or_sparse_pdf" in ids
