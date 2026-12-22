from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _isolated_ultron_home(tmp_path, monkeypatch):
    """Never let a test touch the real ~/.ultron."""
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path / "ultron_home"))
    monkeypatch.delenv("ULTRON_DISABLE_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("ULTRON_SEARXNG_AUTO_START", "0")
    monkeypatch.setenv("ULTRON_DOCX_PDF_CONVERTER", "none")
    monkeypatch.setenv("ULTRON_PDF_RASTERIZER", "none")


@pytest.fixture(autouse=True)
def _reset_http_overrides():
    from ultron.stages import http_factory

    http_factory.reset_test_overrides()
    yield
    http_factory.reset_test_overrides()


@pytest.fixture(autouse=True)
def _no_source_request_limits(monkeypatch):
    """Lift the per-source request limits, which mock sources do not need; their own tests set them again."""
    from ultron.stages import request_limits

    monkeypatch.setattr(request_limits, "REQUEST_LIMITS", {})


@pytest.fixture(autouse=True)
def _no_live_successfactors_dns(monkeypatch):
    """Provide an empty CNAME answer unless a test supplies its own DNS fixture."""
    import dns.resolver

    def empty_answer(name, *_args, **_kwargs):
        return SimpleNamespace(canonical_name=name, rrset=None)

    monkeypatch.setattr(dns.resolver, "resolve", empty_answer)


@pytest.fixture(autouse=True)
def _no_live_open_index(monkeypatch):
    """Leave the employer-board index out of every search; its own tests build a local one."""
    from ultron.stages import open_index

    monkeypatch.setattr(open_index, "SNAPSHOT_URL", "missing-open-index.parquet")
    monkeypatch.setattr(open_index, "index_query", lambda _profile: None)


@pytest.fixture
def fixed_hn_datetime(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from ultron.core.feeds import collectors

    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    monkeypatch.setattr(collectors, "datetime", SimpleNamespace(now=lambda _tz: now))
