import time

from ultron.core.extractors import base
from ultron.core.extractors.posting_date import iso_vacancy_date, posting_date_from_text
from ultron.core.models import JobRawPage


def _page(html: str) -> JobRawPage:
    url = "https://example.com/job/1"
    return JobRawPage(url=url, final_url=url, status_code=200, html=html)


def test_many_dates_on_lf_lines_scan_in_linear_time():
    text = "\n".join(f"Webinar 2024-01-{day % 28 + 1:02d}" for day in range(40_000))
    started = time.perf_counter()
    assert posting_date_from_text(text, require_label=True) is None
    assert posting_date_from_text(text) == "2024-01-01"
    assert time.perf_counter() - started < 2.0


def test_label_lookback_stays_on_the_same_line():
    assert posting_date_from_text("Posted\n2024-03-01", require_label=True) is None
    assert posting_date_from_text("Posted on 2024-03-01", require_label=True) == "2024-03-01"


def test_worded_and_unpadded_dates_are_returned_as_iso():
    assert posting_date_from_text("Date posted: 12 January 2022") == "2022-01-12"
    assert posting_date_from_text("Posted 2022/1/5", require_label=True) == "2022-01-05"
    assert posting_date_from_text("Publicado el 3 enero 2025", require_label=True) == "2025-01-03"
    assert posting_date_from_text("Posted 7 Sept 2024", require_label=True) == "2024-09-07"


def test_non_dates_are_skipped_for_the_next_real_date():
    assert posting_date_from_text("Team of 12 engineers 2024 Posted 2024-02-30 then 2024-02-03") == "2024-02-03"
    assert posting_date_from_text("Over 15 people 2023") is None


def test_verified_worded_date_is_usable_downstream():
    job = base.parse_generic(_page("<h1>Data Engineer</h1><p>Date posted: 12 January 2022</p>"))
    assert job.posting_date == "2022-01-12"
    assert job.posting_date_verified
    assert iso_vacancy_date(job.posting_date) == "2022-01-12"
