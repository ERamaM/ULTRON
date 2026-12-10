"""A Workday listing stops once it runs dry of the profile's role family (``WORKDAY_DRY_PAGES``)."""

from __future__ import annotations

from ultron.core.ats.clients import FETCHERS, fetch_vendor_jobs, workday
from ultron.core.ats.clients.workday import WORKDAY_DRY_PAGES


class _PagedBoard:
    """A Workday board of ``pages`` full pages; ``family_page`` holds one title of the family (``Finance ...``)."""

    def __init__(self, pages: int, family_page: int | None = None, facets: list | None = None):
        self.pages = pages
        self.family_page = family_page
        self.facets = facets or []
        self.requests: list[dict] = []

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        self.requests.append(json_body)
        page = json_body["offset"] // 20
        tag = "c" if json_body["appliedFacets"] else "b"
        jobs = [{"title": f"Plant Operator {tag}{page}-{i}", "externalPath": f"/job/{tag}{page}-{i}"} for i in range(20)]
        if page == self.family_page and not json_body["appliedFacets"]:
            jobs[3]["title"] = "Finance Business Partner"
        return {"total": self.pages * 20, "jobPostings": jobs, "facets": self.facets if page == 0 else []}

    def request_text(self, url, timeout=None):
        return ""


def _in_family(title: str) -> bool:
    return title.startswith("Finance")


def test_listing_without_family_titles_stops_after_the_dry_pages():
    board = _PagedBoard(pages=60)
    postings = workday.fetch_workday_jobs("acme.wd3.myworkdayjobs.com/External", client=board, in_family=_in_family)
    assert len(board.requests) == WORKDAY_DRY_PAGES
    assert len(postings) == WORKDAY_DRY_PAGES * 20


def test_a_family_title_restarts_the_dry_count():
    board = _PagedBoard(pages=60, family_page=3)
    postings = workday.fetch_workday_jobs("acme.wd3.myworkdayjobs.com/External", client=board, in_family=_in_family)
    assert len(board.requests) == 3 + 1 + WORKDAY_DRY_PAGES
    assert "Finance Business Partner" in {posting.title for posting in postings}


def test_without_a_family_test_every_page_is_listed():
    board = _PagedBoard(pages=12)
    workday.fetch_workday_jobs("acme.wd3.myworkdayjobs.com/External", client=board)
    assert len(board.requests) == 12


def test_the_country_listing_runs_dry_on_its_own_count():
    facets = [{"facetParameter": "locationCountry", "values": [{"id": "es-id", "descriptor": "Spain"}]}]
    board = _PagedBoard(pages=60, family_page=1, facets=facets)
    workday.fetch_workday_jobs("acme.wd3.myworkdayjobs.com/External", client=board, in_family=_in_family,
                               preferred_locations=("Spain",))
    country = [req for req in board.requests if req["appliedFacets"]]
    broad = [req for req in board.requests if not req["appliedFacets"]]
    assert len(country) == WORKDAY_DRY_PAGES
    assert len(broad) == 1 + 1 + WORKDAY_DRY_PAGES


def test_verification_never_applies_the_family_test(monkeypatch):
    seen = {}

    def fake(board, timeout, *, client, max_pages=None, preferred_locations=(), in_family=None):
        seen.update(max_pages=max_pages, in_family=in_family)
        return []

    monkeypatch.setitem(FETCHERS, "workday", fake)
    fetch_vendor_jobs("workday", "acme.wd3.myworkdayjobs.com/External", client=object(), timeout=5,
                      verify_only=True, in_family=_in_family)
    assert seen == {"max_pages": 2, "in_family": None}
    fetch_vendor_jobs("workday", "acme.wd3.myworkdayjobs.com/External", client=object(), timeout=5,
                      in_family=_in_family)
    assert seen["in_family"] is _in_family


def test_the_board_sweep_hands_the_family_test_to_workday_boards_only(monkeypatch):
    from types import SimpleNamespace

    from ultron.stages import board_sweep

    calls: dict[str, dict] = {}

    def fetch(vendor, board, **options):
        calls[vendor] = options
        return []

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    client = SimpleNamespace(vendor_allowance=lambda vendor: None, vendors_blocked=list)
    items = [(0, SimpleNamespace(seed_id="workday:a", ats="workday", board_identifier="a.wd3.myworkdayjobs.com/X")),
             (1, SimpleNamespace(seed_id="lever:b", ats="lever", board_identifier="b"))]
    board_sweep.sweep_boards(items, client, timeout=5, in_family=_in_family)
    assert calls["workday"]["in_family"] is _in_family
    assert "in_family" not in calls["lever"]
