"""Report files are private to the user and redacted."""

from __future__ import annotations


def test_reports_are_redacted_and_private(tmp_path, monkeypatch):
    import os
    import stat

    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path / "ultron-eval-test"))
    token = "abcdef" + "123456"
    path = safe_paths.write_report("arm.json", f'{{"identity_key": "url://x?access_token={token}"}}')
    text = path.read_text(encoding="utf-8")
    assert token not in text
    if hasattr(os, "getuid"):
        assert stat.S_IMODE(os.stat(safe_paths.REPORTS_DIR).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_redacted_json_report_still_parses_and_keys_are_redacted(tmp_path, monkeypatch):
    import json

    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path / "ultron-eval-test"))
    token = "abcdef" + "123456"
    key = f"url://jobs.example.test/1?access_token={token}"
    report = {"identities": {key: {"recorded": "keep"}}, "changes": [{"identity_key": key, "after": "discard"}]}
    path = safe_paths.write_report("arm.json", json.dumps(report))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert token not in json.dumps(data)
    assert len(data["identities"]) == 1 and data["changes"][0]["after"] == "discard"


def test_redacted_identity_keys_stay_distinct_and_stable(tmp_path, monkeypatch):
    import json

    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path / "ultron-eval-test"))
    a = "url://careers.example.test/apply?token=" + "1" * 12
    b = "url://careers.example.test/apply?token=" + "2" * 12
    report = {"identities": {a: {"recorded": "keep"}, b: {"recorded": "discard"}}}
    first = json.loads(safe_paths.write_report("one.json", json.dumps(report)).read_text(encoding="utf-8"))
    second = json.loads(safe_paths.write_report("two.json", json.dumps(report)).read_text(encoding="utf-8"))
    assert len(first["identities"]) == 2
    assert first == second
    assert "1" * 12 not in json.dumps(first) and "2" * 12 not in json.dumps(first)


def test_read_report_rejects_a_file_resolving_outside(tmp_path, monkeypatch):
    import pytest
    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path / "ultron-eval-test"))
    safe_paths.write_report("in.json", "{}")
    monkeypatch.setattr(safe_paths, "inside", lambda path, folder: False)
    with pytest.raises(safe_paths.UnsafePathError, match="link or resolves outside"):
        safe_paths.read_report("in.json")


def test_remove_report_refuses_a_linked_reports_folder(tmp_path, monkeypatch):
    import os

    import pytest
    import safe_paths

    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "s1.labels.yaml").write_text("keep", encoding="utf-8")
    link = tmp_path / "ultron-eval-link"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(link))
    with pytest.raises(safe_paths.UnsafePathError):
        safe_paths.remove_report("s1.labels.yaml")
    assert (target / "s1.labels.yaml").read_text(encoding="utf-8") == "keep"


def test_remove_report(tmp_path, monkeypatch):
    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path / "ultron-eval-test"))
    safe_paths.write_report("gone.yaml", "x")
    assert safe_paths.remove_report("gone.yaml") is True
    assert safe_paths.remove_report("gone.yaml") is False


def test_failed_redaction_preserves_existing_report(tmp_path, monkeypatch):
    import pytest
    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path))
    safe_paths.write_report("s1.state.json", '{"previous": true}')

    def fail_redaction(_text):
        raise ValueError("report conversion failed")

    monkeypatch.setattr(safe_paths, "_redacted", fail_redaction)
    with pytest.raises(ValueError, match="report conversion failed"):
        safe_paths.write_report("s1.state.json", '{"previous": false}')
    assert safe_paths.read_report("s1.state.json") == '{\n  "previous": true\n}\n'


def test_failed_publication_preserves_existing_report(tmp_path, monkeypatch):
    import os

    import pytest
    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path))
    path = safe_paths.write_report("s1.labels.yaml", "first label set")

    def fail_replace(_source, _target):
        assert path.read_text(encoding="utf-8") == "first label set"
        raise OSError("publication interrupted")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="publication interrupted"):
        safe_paths.write_report("s1.labels.yaml", "second label set")
    assert path.read_text(encoding="utf-8") == "first label set"
    assert list(tmp_path.iterdir()) == [path]


def test_long_existing_report_can_be_replaced(tmp_path, monkeypatch):
    import pytest
    import safe_paths

    monkeypatch.setattr(safe_paths, "REPORTS_DIR", str(tmp_path))
    path = tmp_path / ("r" * 250 + ".json")
    try:
        path.write_text("old", encoding="utf-8")
    except OSError:
        pytest.skip("filesystem does not allow this test path")
    assert safe_paths.write_report(path.name, "new") == path
    assert path.read_text(encoding="utf-8") == "new"
