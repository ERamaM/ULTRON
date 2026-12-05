"""A re-finalize overwrites the run's own results.xlsx."""

from __future__ import annotations

from ultron.commands import filter as filter_command


# Live (campaign E15): a second ``finalize --xlsx`` failed with "Workbook already exists".
def test_finalize_xlsx_overwrites_the_run_workbook(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(filter_command, "finalize", lambda run_id: {"outputs": {}})

    def export(run_id, out_path=None, *, force=False):
        calls.append(force)
        return tmp_path / "results.xlsx"

    monkeypatch.setattr(filter_command.xlsx, "export_run_to_excel", export)
    payload = filter_command._finalize("run-1", with_xlsx=True)
    assert calls == [True] and "xlsx_error" not in payload
