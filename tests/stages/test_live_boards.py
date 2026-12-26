"""What a live employer board adds to a search and how its listing answers for unreadable pages."""

from ultron.core.ats.clients.base import AtsPosting
from ultron.toolkit.inspect import _prefer_board
from ultron.toolkit.live_boards import LiveBoards

PROFILE = {"criteria": {
    "target_titles": ["Demand Planner"], "exclusion_terms": ["manager"], "seniority": {"excluded_terms": ["intern"]},
    "remote_policy": {"required": "any"}, "location_scope": {"preferred": ["Monterrey", "Mexico"], "eligibility_terms": []}}}
ROWS = [{"url": "https://jobs.lever.co/acme/1", "location": "Monterrey, Mexico"},
        {"url": "https://jobs.lever.co/acme/2", "location": "Austin; Mexico City"}]


def _posting(title="Demand Planner", location="Monterrey, Mexico", number=9):
    return AtsPosting(title=title, location=location, apply_url=f"https://jobs.lever.co/acme/{number}")


def test_a_new_posting_needs_the_role_and_a_place_of_the_map():
    keep = LiveBoards(PROFILE, ROWS, [])
    assert keep(_posting()) and keep(_posting(location="Lima; Monterrey, Mexico"))
    assert not keep(_posting("Nurse")) and not keep(_posting("Demand Planner Intern"))
    assert not keep(_posting("Demand Planner Manager")) and not keep(_posting(location="Chicago"))
    assert not keep(_posting(location="Austin"))  # one of several places in a row of the map
    assert not keep(_posting(location=""))


def test_a_posting_the_search_asked_for_is_always_kept():
    assert LiveBoards(PROFILE, ROWS, [ROWS[0]["url"]])(_posting("Renamed role", "Elsewhere", number=1))
    assert not LiveBoards(PROFILE, ROWS, [])(_posting("Renamed role", "Elsewhere", number=1))


def test_the_board_answers_for_a_page_that_could_not_be_read():
    def listed(number):
        return {"id": str(number), "url": f"u{number}", "status": "listed"}, {"identity_key": str(number)}
    read = [{"url": "u1", "status": "failed"}, {"url": "u2", "status": "closed"}, {"url": "u3", "status": "failed"}]
    dossiers, cache = _prefer_board(read, [], {"u1": listed(1), "u2": listed(2), "u4": listed(4)})
    assert [(d["url"], d["status"], d.get("on_board")) for d in dossiers] == [
        ("u2", "closed", None), ("u3", "failed", None), ("u1", "listed", True), ("u4", "listed", True)]
    assert [row["identity_key"] for row in cache] == ["1", "4"]


def test_a_board_adds_its_open_postings_and_never_a_closed_one(monkeypatch):
    from types import SimpleNamespace

    from ultron.core.models import AtsBoardSeed
    from ultron.toolkit import inspect

    seed = AtsBoardSeed(seed_id="api_lever_acme", company="Acme", ats="lever", board_identifier="acme")
    found = [({"id": f"lever:acme:{n}", "url": f"https://jobs.lever.co/acme/{n}", "status": status}, {"identity_key": n})
             for n, status in ((1, "open"), (2, "closed"), (3, "listed"), (4, "open"))]
    monkeypatch.setattr(inspect, "list_board", lambda *_args, **_options: [])
    monkeypatch.setattr(inspect, "board_dossiers", lambda *_args, **_options: tuple(map(list, zip(*found, strict=True))))
    session = SimpleNamespace(postings_only=True, live=object(), timeout=5, context=None, detail=False,
                              _is_live=lambda _seed: True, _direct_detail=lambda _seed: False,
                              _unverified=lambda _seed: False, _postings=lambda items, _client: ([], []))
    unit = SimpleNamespace(seed=seed, items=[("https://jobs.lever.co/acme/1", "Acme")])
    dossiers, _cache = inspect.InspectionSession._board_postings(session, unit, object())
    assert [(d["id"], d.get("on_board")) for d in dossiers] == [
        ("lever:acme:1", None), ("lever:acme:3", True), ("lever:acme:4", True)]
