"""``ultron find``: the compact index, the table of opened postings and saving by line number."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from test_open_index import ONSITE, REMOTE, SCHEMA, _row

from ultron.cli import main
from ultron.commands import toolkit
from ultron.core.feeds import board_index
from ultron.infra import home
from ultron.infra.remote_parquet import RemoteParquetError
from ultron.stages import open_index
from ultron.toolkit import find
from ultron.toolkit.inspect import cached_postings

SLUG = "planner"
LONG = "Lead the planning work. " * 12
_spec = importlib.util.spec_from_file_location(
    "build_board_index", Path(__file__).resolve().parents[2] / "tools" / "build_board_index.py")
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


@pytest.fixture
def compact(tmp_path, monkeypatch):
    """Build the compact index of some snapshot rows and point the reader at it."""
    def write(rows):
        source, target = tmp_path / "all.parquet", tmp_path / "board-index.parquet"
        with duckdb.connect() as conn:
            conn.execute(f"CREATE TABLE jobs ({', '.join(f'{k} {v}' for k, v in SCHEMA.items())})")
            conn.executemany(f"INSERT INTO jobs VALUES ({', '.join('?' * len(SCHEMA))})",
                             [[row[key] for key in SCHEMA] for row in rows])
            conn.execute(f"COPY jobs TO '{source.as_posix()}' (FORMAT parquet)")
        monkeypatch.setenv(open_index.COMPACT_ENV, target.as_posix())
        return builder.build(source.as_posix(), target.as_posix(), min_rows=0)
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


def test_the_compact_index_keeps_only_open_employer_postings(compact):
    assert compact([_row(), _row(is_stale=True), _row(ats_type="builtin"), _row(url="http://acme.example/1")]) == 1


def test_a_build_that_lost_most_postings_fails(tmp_path, compact):
    compact([_row()])
    with pytest.raises(ValueError, match="incomplete"):
        builder.build((tmp_path / "all.parquet").as_posix(), (tmp_path / "again.parquet").as_posix())


def test_the_builder_writes_the_index_in_the_current_folder(monkeypatch, capsys):
    monkeypatch.setattr(builder, "build", lambda source, target: 7 if target == "board-index.parquet" else 0)
    assert builder.main() == 0 and capsys.readouterr().out == "7 postings\n"


def test_a_remote_profile_reads_remote_and_unstated_postings_of_its_area(compact):
    spain = {"country_iso": "ES", "region": "Europe", "location": "Spain"}
    germany = {**spain, "country_iso": "DE", "location": "Berlin"}
    compact([
        _row("AI Engineer", **spain, company="unstated"), _row("AI Engineer", **germany, is_remote=True, company="europe"),
        _row("AI Engineer", company="anywhere", location="Remote", country_iso=None, region=None),
        _row("AI Engineer", **spain, workplace_type="onsite", company="onsite"), _row("AI Engineer", **germany, company="berlin"),
        _row("AI Engineer", country_iso="US", is_remote=True, company="us"),
    ])
    status, rows = open_index.board_index_rows(REMOTE)
    assert status == {"status": "ok"} and {row["company_name"] for row in rows} == {"unstated", "europe", "anywhere"}
    assert open_index.board_index_rows(REMOTE)[0] == {"status": "cached"}


def test_a_profile_without_roles_or_places_asks_nothing():
    assert board_index.index_queries({"criteria": {}}) == []
    assert open_index.board_index_rows({"criteria": {}}) == ({"status": "no_query"}, [])


def test_the_public_snapshot_replaces_an_unreadable_compact_index(monkeypatch):
    def broken(*_args):
        raise RemoteParquetError("HTTP 404")
    monkeypatch.setattr(open_index, "_read_compact", broken)
    monkeypatch.setattr(open_index, "open_index_rows", lambda _profile, broad: ({"status": "ok"}, [broad]))
    assert open_index.board_index_rows(ONSITE) == ({"status": "ok", "compact_index_error": "HTTP 404"}, [True])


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
    assert [row["company_name"] for row in open_index.board_index_rows(profile)[1]] == ["Region"]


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
