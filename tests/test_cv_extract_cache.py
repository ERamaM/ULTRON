import json
import subprocess
import sys
from pathlib import Path

import pytest

from ultron.cv import extract


def test_pdf_extraction_reuses_content_across_processes(tmp_path, monkeypatch):
    calls = []

    def inspect(content, **_limits):
        calls.append(content)
        return [content.decode()], {"page_count": 1}

    monkeypatch.setattr(extract, "subprocess_pdf_inspector", inspect)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"Candidate text")
    renamed = tmp_path / "copy.pdf"
    renamed.write_bytes(source.read_bytes())
    assert extract.extract_cv(source).text == "Candidate text"
    assert extract.extract_cv(renamed).text == "Candidate text"
    assert len(calls) == 1

    program = """from pathlib import Path
import sys
from ultron.cv import extract
def no_worker(*args, **kwargs):
    raise AssertionError("PDF worker ran despite persistent cache")
extract.subprocess_pdf_inspector = no_worker
print(extract.extract_cv(Path(sys.argv[1])).text)
"""
    result = subprocess.run([sys.executable, "-c", program, str(renamed)], capture_output=True, check=True)
    assert result.stdout.decode().strip() == "Candidate text"
    source.write_bytes(b"Revised candidate text")
    assert extract.extract_cv(source).text == "Revised candidate text"
    assert len(calls) == 2


def test_invalid_cache_entry_is_rebuilt(tmp_path, monkeypatch):
    from os import environ

    source = tmp_path / "source.pdf"
    source.write_bytes(b"first")
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda *a, **k: (["text"], {"page_count": 1}))
    extract.extract_cv(source)
    entry, = (Path(environ["ULTRON_HOME"]) / "cv" / "cache").glob("*.json")
    payload = json.loads(entry.read_text(encoding="utf-8"))
    payload["sha256"] = "0" * 64
    entry.write_text(json.dumps(payload), encoding="utf-8")
    program = """from pathlib import Path
import sys
from ultron.cv import extract
extract.subprocess_pdf_inspector = lambda *a, **k: (["new parse"], {"page_count": 1})
print(extract.extract_cv(Path(sys.argv[1])).text)
"""
    result = subprocess.run([sys.executable, "-c", program, str(source)], capture_output=True, check=True)
    assert result.stdout.decode().strip() == "new parse"


def test_symlink_cache_is_ignored(tmp_path, monkeypatch):
    cache = tmp_path / "home" / "cv" / "cache"
    cache.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        cache.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path / "home"))
    source = tmp_path / "source.pdf"
    source.write_bytes(b"first")
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda *a, **k: (["text"], {"page_count": 1}))
    assert extract.extract_cv(source).text == "text"
    assert not list(outside.iterdir())



def test_pdf_nondefault_limits_do_not_reuse_the_default_cache(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"first")
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda *a, **k: (["default"], {"page_count": 1}))
    monkeypatch.setattr(extract, "_run_pdf_worker", lambda *a, **k: {"pages": ["custom"]})
    assert extract.extract_cv(source).text == "default"
    assert extract.extract_cv(source, max_chars=32).text == "custom"


def test_docx_audit_and_extract_share_source_inspection(tmp_path, monkeypatch):
    from ultron.cv import ats, docx_reader, docx_writer

    source = tmp_path / "source.docx"
    source.write_bytes(docx_writer.render_docx_bytes(docx_writer.parse_markdown_cv("# Ada Example")))
    raw_parse = docx_reader.inspect_docx
    calls = []

    def inspect(data):
        calls.append(data)
        return raw_parse(data)

    monkeypatch.setattr(docx_reader, "inspect_docx", inspect)
    payload = ats.audit_cv(source, write_report=False)
    assert payload["chars"] == len(extract.extract_cv(source).text)
    assert len(calls) == 1
