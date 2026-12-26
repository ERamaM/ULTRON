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
    keep = LiveBoards(PROFILE, ROWS)
    assert keep(_posting()) and keep(_posting(location="Lima; Monterrey, Mexico"))
    assert not keep(_posting("Nurse")) and not keep(_posting("Demand Planner Intern"))
    assert not keep(_posting("Demand Planner Manager")) and not keep(_posting(location="Chicago"))
    assert not keep(_posting(location="Austin"))  # one of several places in a row of the map
    assert not keep(_posting(location=""))


def test_a_posting_the_search_asked_for_is_always_kept():
    assert LiveBoards(PROFILE, ROWS)(_posting("Renamed role", "Elsewhere", number=1))


def test_the_board_answers_for_a_page_that_could_not_be_read():
    def listed(number):
        return {"id": str(number), "url": f"u{number}", "status": "listed"}, {"identity_key": str(number)}
    read = [{"url": "u1", "status": "failed"}, {"url": "u2", "status": "closed"}, {"url": "u3", "status": "failed"}]
    dossiers, cache = _prefer_board(read, [], {"u1": listed(1), "u2": listed(2), "u4": listed(4)})
    assert [(d["url"], d["status"], d.get("on_board")) for d in dossiers] == [
        ("u2", "closed", None), ("u3", "failed", None), ("u1", "listed", True), ("u4", "listed", True)]
    assert [row["identity_key"] for row in cache] == ["1", "4"]
