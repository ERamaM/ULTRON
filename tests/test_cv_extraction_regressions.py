"""Regression tests for best-effort PDF metadata, odd .docx archives and the PDF worker env."""

from __future__ import annotations

import io
import os
import struct
import zipfile

import pytest

from ultron.cv import extract as cv
from ultron.cv.docx_reader import extract_docx_text, inspect_docx
from ultron.cv.worker import extract_pdf_inspection


def _pdf(text: str, *, media_box: str = "[0 0 300 144]", trailer_extra: str = "") -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox {media_box} /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>".encode(),
    ]
    stream = f"BT /F1 12 Tf 72 72 Td ({text}) Tj ET\n".encode("latin-1")
    objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    chunks = [b"%PDF-1.4\n"]
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(sum(len(c) for c in chunks))
        chunks.append(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = sum(len(c) for c in chunks)
    lines = ["xref", f"0 {len(objects) + 1}", "0000000000 65535 f "] + [f"{o:010d} 00000 n " for o in offsets]
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R {trailer_extra}>>\nstartxref\n{xref}\n%%EOF\n"
    return b"".join(chunks) + ("\n".join(lines) + "\n").encode() + trailer.encode()


@pytest.mark.parametrize(
    "kwargs",
    [{"media_box": "[0 0 300]"}, {"trailer_extra": "/Info [1 2] "}],
)
def test_malformed_optional_pdf_metadata_keeps_extracted_text(kwargs: dict) -> None:
    pages, metadata = extract_pdf_inspection(_pdf("Hello world", **kwargs), max_pages=5, max_chars=10_000)
    assert pages == ["Hello world"]
    assert metadata["page_count"] == 1


def test_malformed_media_box_reports_unknown_size() -> None:
    _, metadata = extract_pdf_inspection(_pdf("Hello", media_box="[0 0 300]"), max_pages=5, max_chars=10_000)
    assert metadata["page_width_pt"] is None
    assert metadata["page_height_pt"] is None


def test_valid_pdf_metadata_is_still_collected() -> None:
    _, metadata = extract_pdf_inspection(_pdf("Hello"), max_pages=5, max_chars=10_000)
    assert (metadata["page_width_pt"], metadata["page_height_pt"]) == (300.0, 144.0)


def _docx_with_unsupported_zip_version() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    data = bytearray(buffer.getvalue())
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<H", data, central + 6, 148)  # "version needed to extract" 14.8
    return bytes(data)


@pytest.mark.parametrize("reader", [extract_docx_text, inspect_docx])
def test_unsupported_zip_version_is_a_typed_error(reader) -> None:
    with pytest.raises(cv.CvExtractionError) as excinfo:
        reader(_docx_with_unsupported_zip_version())
    assert excinfo.value.code == "no_extractable_text"


def test_relative_pythonpath_entries_are_made_absolute(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([".", "src", ""]))
    parts = cv._pdf_worker_env()["PYTHONPATH"].split(os.pathsep)
    assert parts[:2] == [str(tmp_path), str(tmp_path / "src")]
    assert all(os.path.isabs(part) for part in parts)
