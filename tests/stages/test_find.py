"""``ultron find``: the compact index, the table of opened postings and saving by line number."""

import json
import os
import time
from types import SimpleNamespace

import duckdb
import pytest
from test_open_index import ONSITE, REMOTE, SCHEMA, _row

from ultron.cli import main
from ultron.commands import toolkit
from ultron.core.feeds import board_index
from ultron.infra import home
from ultron.stages import board_map
from ultron.toolkit import find
from ultron.toolkit.inspect import cached_postings

SLUG = "planner"
LONG = "Lead the planning work. " * 12
@pytest.fixture
def compact(tmp_path, monkeypatch):
    """Publish snapshot rows as one source file; the map is built from it on first use."""
    def write(rows):
        source = tmp_path / "jobs.parquet"
        with duckdb.connect() as conn:
            conn.execute(f"CREATE TABLE jobs ({', '.join(f'{k} {v}' for k, v in SCHEMA.items())})")
            conn.executemany(f"INSERT INTO jobs VALUES ({', '.join('?' * len(SCHEMA))})",
                             [[row[key] for key in SCHEMA] for row in rows])
            conn.execute(f"COPY jobs TO '{source.as_posix()}' (FORMAT parquet)")
        (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(board_index, "SOURCE_BASE", tmp_path.as_posix())
        monkeypatch.setattr(board_index, "map_sources", lambda _manifest: [source.as_posix()])
        monkeypatch.setattr(board_map, "MIN_ROWS", 0)
    return write


@pytest.fixture
def pages(monkeypatch):
    """Answer page readings by company: a status, or changes to an open dossier."""
    answers = {}

    class Session:
        def __init__(self, run, *_args, **options):
            assert options["paced_vendors"] == {"workday"}

        def inspect(self, targets):
            dossiers, cache = [], []
            dossiers.extend(dict(row) for row in answers.get("more", ()))
            for url, company in targets:
                answer = answers.get(company, {})
                changes = {"status": answer} if isinstance(answer, str) else dict(answer)
                body = changes.pop("body", "")
                dossier = {"id": f"page:{company}", "url": url, "title": "Seen on the page", "company": "Page",
                           "location": "Location (City)", "status": "open", "salary": "", **changes}
                dossiers.append(dossier)
                if dossier["status"] == "open":
                    cache.append({"identity_key": dossier["id"], "status": "open", "url": url, "source_type": "web_search",
                                  "source_key": "", "job": {"title": "Demand Planner", "company": company,
                                                            "apply_url": url, "body_text": body}})
            return SimpleNamespace(dossiers=dossiers, cache=cache)

    monkeypatch.setattr(find, "InspectionSession", Session)
    monkeypatch.setattr(find, "run_context", lambda slug, _preset: {"profile_slug": slug, "profile_snapshot": ONSITE})
    return answers


def _lines(text):
    return [line.split("|") for line in text.splitlines()[4:]]


def _map():
    return home.ultron_home() / "toolkit" / board_map.FILE


def test_the_map_holds_only_open_employer_postings(compact):
    compact([_row(), _row(is_stale=True), _row(ats_type="builtin"), _row(url="http://acme.example/1")])
    path, error = board_map.ensure_map()
    assert (path, error) == (_map(), "")
    with duckdb.connect() as conn:
        assert conn.execute("SELECT count(*) FROM read_parquet(?)", [path.as_posix()]).fetchone() == (1,)


def test_a_map_is_built_once_and_again_when_it_is_old(compact, monkeypatch):
    compact([_row()])
    builds = []
    build = board_map._build
    monkeypatch.setattr(board_map, "_build", lambda path: (builds.append(path), build(path)))
    board_map.ensure_map()
    board_map.ensure_map()
    assert len(builds) == 1
    week_ago = time.time() - 8 * 86_400
    os.utime(_map(), (week_ago, week_ago))
    board_map.ensure_map()
    assert len(builds) == 2


def test_an_old_map_is_kept_when_the_new_one_is_incomplete(compact, monkeypatch):
    compact([_row()])
    board_map.ensure_map()
    week_ago = time.time() - 8 * 86_400
    os.utime(_map(), (week_ago, week_ago))
    monkeypatch.setattr(board_map, "MIN_ROWS", 5)
    status, rows = board_map.map_rows(ONSITE)
    assert status["map_error"] == "map_incomplete" and status["status"] == "ok" and len(rows) == 1
    assert not _map().with_suffix(".new").exists()


def test_a_manifest_that_is_not_json_builds_nothing(compact, tmp_path):
    compact([_row()])
    (tmp_path / "manifest.json").write_text("<html>", encoding="utf-8")
    assert board_map.ensure_map() == (None, "manifest_unreadable")


def test_the_manifest_only_chooses_among_accepted_systems():
    listed = {"by_ats": {"ashby": {"parquet": "https://evil.example/x"}, "linkedin": {}}}
    assert board_index.map_sources(listed) == ["https://storage.stapply.ai/jobs/v1/ashby/jobs.parquet"]
    assert board_index.map_sources({"by_ats": []}) == []


def test_a_remote_profile_reads_remote_and_unstated_postings_of_its_area(compact):
    spain = {"country_iso": "ES", "region": "Europe", "location": "Spain"}
    germany = {**spain, "country_iso": "DE", "location": "Berlin"}
    compact([
        _row("AI Engineer", **spain, company="unstated"), _row("AI Engineer", **germany, is_remote=True, company="europe"),
        _row("AI Engineer", company="anywhere", location="Remote", country_iso=None, region=None),
        _row("AI Engineer", **spain, workplace_type="onsite", company="onsite"), _row("AI Engineer", **germany, company="berlin"),
        _row("AI Engineer", country_iso="US", is_remote=True, company="us"),
    ])
    status, rows = board_map.map_rows(REMOTE)
    assert status["status"] == "ok" and status["employers_from"] and {row["company_name"] for row in rows} == {"unstated", "europe", "anywhere"}


def test_a_profile_without_roles_or_places_asks_nothing():
    assert board_index.index_queries({"criteria": {}}) == []
    assert board_map.map_rows({"criteria": {}}) == ({"status": "no_query"}, [])


def test_the_public_snapshot_replaces_a_missing_map(monkeypatch):
    monkeypatch.setattr(board_map, "ensure_map", lambda: (None, "timeout"))
    monkeypatch.setattr(board_map, "open_index_rows", lambda _profile, broad: ({"status": "ok"}, [broad]))
    assert board_map.map_rows(ONSITE) == ({"status": "ok", "map_error": "timeout"}, [True])


def test_an_unreadable_map_falls_back_to_the_snapshot(monkeypatch, tmp_path):
    broken = tmp_path / "map.parquet"
    broken.write_text("not parquet", encoding="utf-8")
    monkeypatch.setattr(board_map, "ensure_map", lambda: (broken, ""))
    monkeypatch.setattr(board_map, "open_index_rows", lambda _profile, broad: ({"status": "ok"}, []))
    assert board_map.map_rows(ONSITE)[0]["map_error"]


@pytest.mark.parametrize("first", ["open", "closed"])
def test_other_open_postings_of_an_employer_follow_its_own(compact, pages, monkeypatch, first):
    lever = {"ats_type": "lever", "url": "https://jobs.lever.co/first/1"}
    compact([_row(company="First", **lever), _row(company="Second")])
    pages["First"] = first  # the reading of a page does not name its board
    pages["more"] = [
        {"id": "lever:first:9", "title": "Demand Planner II", "company": "First", "via": "same_board", "on_board": True,
         "status": "listed", "board": "lever:first", "url": "https://jobs.lever.co/first/9", "location": "Monterrey"},
        {"id": "lever:first:8", "title": "Seen Planner", "company": "First", "via": "same_board", "on_board": True,
         "status": "open", "board": "lever:first", "url": "https://jobs.lever.co/first/8", "location": "Monterrey"}]
    flag = find.flag_memory
    monkeypatch.setattr(find, "flag_memory", lambda slug, rows: (flag(slug, rows), [
        row.update(memory="seen") for row in rows if row["title"].startswith("Seen")]))
    text = find.find_postings(SLUG)
    lines = _lines(text)
    assert "1 more from their employers" in text and "Seen Planner" not in text
    at = next(i for i, line in enumerate(lines) if line[1] == "Demand Planner II")
    assert (lines[at - 1][2] == "First") is (first == "open" and at > 0) and lines[at][6] == "open on the employer's board, text not read"
    assert find._table_rows(SLUG)[at]["read"] is True


def test_the_table_has_one_line_per_posting_that_is_not_closed(compact, pages):
    compact([_row(company="Open"), _row(company="Gone"), _row(company="Shell"), _row("Planner, demand side", company="Loose")])
    pages.update({"Gone": "closed", "Shell": "unusable", "Loose": {"role_excerpt": "Plan | demand"},
                  "Open": {"body": "At least 3 years of experience. $20,000. Join us! " + LONG, "salary": "USD 20000 monthly"}})
    text = find.find_postings(SLUG)
    assert "source: open_index status=ok" in text and "2 open, 1 closed, 1 not read" in text and "next: none" in text
    rows = {line[2]: line for line in _lines(text)}
    assert set(rows) == {"Open", "Shell", "Loose"}
    assert rows["Open"][1:] == ["Demand Planner", "Open", "Monterrey, Mexico", "3+",
                                "20000 monthly (currency not stated)", ""]
    assert rows["Shell"][6] == "page not read (Workday limits requests)"


@pytest.mark.parametrize(("url", "note"), [
    ("https://acme.wd5.myworkdayjobs.com/x/job/1", "page not read (Workday limits requests)"),
    ("https://apply.workable.com/acme/j/1", "page not read (Workable limits requests)"),
    ("https://acme.fa.em2.oraclecloud.com/job/1", "page not read (needs a browser)"),
    ("https://acme.zohorecruit.eu/jobs/1", "page not read (needs a browser)"),
    ("https://notcsod.com/1", "page not read"),
])
def test_an_unread_page_says_why(url, note):
    assert find._note({"status": "listed", "url": url}, "", known={"en"}, remote=False, family=True) == note


def test_a_page_that_needs_a_browser_is_listed_without_opening_it(compact, pages):
    compact([_row(url="https://acme.csod.com/job/1", ats_type="cornerstone")])
    text = find.find_postings(SLUG)
    assert "0 open, 0 closed, 1 not read" in text and _lines(text)[0][6] == "page not read (needs a browser)"


def test_a_title_outside_the_role_family_shows_its_text():
    dossier = {"status": "open", "role_excerpt": "Plan | demand"}
    assert find._note(dossier, LONG, known={"en"}, remote=False, family=False) == "Plan / demand"


def test_dollars_and_large_numbers_are_read_with_care():
    dossier = {"status": "open", "title": "T", "company": "C", "salary": "USD 90000 annual",
               "applicant_locations": "Spain", "required_language_mismatch": True}
    line = find._line(1, dossier, "Over 19 years of experience. US$90,000. " + LONG, known={"en"}, remote=True, family=True)
    assert line == "1|T|C|||USD 90000 annual|asks for another language; Spain"


def test_a_second_page_continues_the_numbers_and_repeats_are_left_out(compact, pages):
    compact([_row(company=f"Company {i}") for i in range(4)])
    pages["Company 1"] = {"id": "page:Company 0"}
    first = find.find_postings(SLUG, limit=2)
    second = find.find_postings(SLUG, limit=2, offset=2)
    assert "next: --offset 2" in first
    numbers = [int(line[0]) for line in _lines(first) + _lines(second)]
    assert numbers == list(range(1, len(numbers) + 1))
    ids = [row["id"] for row in json.loads((home.ultron_home() / "toolkit" / SLUG / find.TABLE_FILE).read_text("utf-8"))]
    assert len(set(ids)) == len(ids) == len(numbers)


def test_the_choice_is_saved_best_first_with_the_agents_own_finds(compact, pages, monkeypatch):
    compact([_row(company=f"Company {i}") for i in range(5)])
    pages["Company 4"] = "unusable"
    find.find_postings(SLUG)
    table = find._table_rows(SLUG)
    ids = [row["id"] for row in table]
    assert set(ids) <= set(cached_postings(SLUG))
    saved = {}
    monkeypatch.setattr(find, "save_shortlist", lambda _slug, rows, **_options: saved.setdefault("rows", rows))
    own = [{"url": "https://a.example/1", "verdict": "keep"}, {"url": "https://a.example/2", "verdict": "keep", "priority": 1}]
    find.save_selection(SLUG, top="3", keep="1-3", unsure="4", discard_rest=True, own=own)
    assert [row.get("id") or row["url"] for row in saved["rows"]] == [
        ids[2], "https://a.example/2", ids[0], ids[1], "https://a.example/1", ids[3], ids[4]]
    assert [row["verdict"] for row in saved["rows"]] == ["keep"] * 5 + ["unsure", "discard"]
    unread = {row["id"] for row in table if not row["read"]}
    assert len(unread) == 1
    assert {row["id"] for row in saved["rows"] if row.get("fit_signals") == [find.NOT_CHECKED]} <= unread
    assert find._judged({"id": "x", "read": False}, {"verdict": "keep"})["eligibility"] == "unknown"


def test_the_saved_posting_has_the_names_the_table_showed(compact, pages):
    compact([_row()])
    find.find_postings(SLUG)
    job = cached_postings(SLUG)["page:Acme"]["job"]
    assert (job["title"], job["company"], job["location"]) == ("Demand Planner", "Acme", "Monterrey, Mexico")


def test_control_characters_never_reach_the_terminal():
    assert find._cell("A\x1b]52;c;x\x07\u202eB | C", 40) == "A ]52;c;x B / C"


def test_a_country_less_posting_of_an_accepted_region_is_read(compact):
    compact([_row("AI Engineer", company="Region", location="LATAM", country_iso=None, region="South America", is_remote=True)])
    profile = {"criteria": {**REMOTE["criteria"], "location_scope": {"preferred": ["Remote LATAM"], "eligibility_terms": []}}}
    assert [row["company_name"] for row in board_map.map_rows(profile)[1]] == ["Region"]


@pytest.mark.parametrize("text", ["0", "6", "3-2", "x", "1-9"])
def test_a_line_that_does_not_exist_is_refused(text):
    with pytest.raises(find.SelectionError):
        find.parse_selection(text, 5)


def test_the_command_prints_the_table_and_reports_bad_input(compact, pages, monkeypatch, capsys):
    compact([_row()])
    monkeypatch.setattr(toolkit, "_check", lambda *_: None)
    assert main(["find", "--profile", SLUG, "--offset", "5"]) == 2
    assert main(["find", "--profile", SLUG, "--keep", "1"]) == 2
    assert main(["find", "--profile", SLUG, "--limit", "0"]) == 2
    capsys.readouterr()
    assert main(["find", "--profile", SLUG]) == 0
    assert capsys.readouterr().out.splitlines()[3] == find.COLUMNS
    monkeypatch.setattr(find, "save_shortlist", lambda _slug, rows, **_options: {"run_id": "r", "saved": len(rows)})
    assert main(["find", "--profile", SLUG, "--keep", "1"]) == 0
    assert json.loads(capsys.readouterr().out) == {"run_id": "r", "saved": 1}
    assert main(["find", "--profile", SLUG, "--discard-rest"]) == 0
    assert json.loads(capsys.readouterr().out)["saved"] == 1
    monkeypatch.setattr(toolkit, "_check", lambda *_: 2)
    assert main(["find", "--profile", SLUG]) == 2
