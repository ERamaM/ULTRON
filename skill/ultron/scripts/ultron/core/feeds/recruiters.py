"""Recruiter and local job sites that take a role query: Michael Page, Tecnoempleo and Amazon Jobs.

Each source is asked only on paths its robots.txt allows (checked 2026-12-05): Michael Page's ``/jobs/<query>``
listing (not ``/search/``, crawl delay 1 s), Tecnoempleo's ``/ofertas-trabajo/`` listing and Amazon Jobs'
``search.json``. Hays, Randstad and Robert Walters disallow their keyword search, so they are not sources.
Every row keeps its own posting link on the source's host; requests stay on that host (``SourceRequest.host``).
Campaign E15/E16 (issue #174): 21 of 33 jobs a Madrid accountant search missed were on Michael Page, and a
junior developer search missed Tecnoempleo and Amazon postings.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote, urlencode, urljoin

from bs4 import BeautifulSoup

from ultron.core.discovery.localization_data import COUNTRY_CODES
from ultron.core.rules.term_matching import normalize_text

# Michael Page's country sites, by ISO 3166-1 alpha-2 code; each serves the same ``/jobs/<query>`` listing.
MICHAEL_PAGE_HOSTS = {
    "es": "www.michaelpage.es", "gb": "www.michaelpage.co.uk", "fr": "www.michaelpage.fr", "de": "www.michaelpage.de",
    "it": "www.michaelpage.it", "pt": "www.michaelpage.pt", "nl": "www.michaelpage.nl", "ie": "www.michaelpage.ie",
    "be": "www.michaelpage.be", "ch": "www.michaelpage.ch",
}
TECNOEMPLEO_HOST = "www.tecnoempleo.com"
AMAZON_JOBS_HOST = "www.amazon.jobs"
# Amazon Jobs filters by ISO 3166-1 alpha-3 code.
_ALPHA3 = {
    "es": "ESP", "gb": "GBR", "fr": "FRA", "de": "DEU", "it": "ITA", "pt": "PRT", "nl": "NLD", "ie": "IRL",
    "be": "BEL", "ch": "CHE", "pl": "POL", "at": "AUT", "se": "SWE", "dk": "DNK", "fi": "FIN", "cz": "CZE",
    "ro": "ROU", "lu": "LUX", "us": "USA", "ca": "CAN", "mx": "MEX", "br": "BRA", "in": "IND", "jp": "JPN",
    "au": "AUS", "sg": "SGP",
}
MAX_TILES = 50
# The listing's experience filter: "1" is "Sin experiencia" and "3" is "1 año" (live check, 2026-12-06).
TECNOEMPLEO_EARLY_CAREER = ",1,3,"
# Pages of 30 rows read from that listing for an early-career profile. In campaign C18 the two GMV graduate roles a
# junior developer search missed were on pages 3 and 4: their titles carry no level word, so no keyword query
# reached them.
TECNOEMPLEO_LEVEL_PAGES = 6
_TECNOEMPLEO_POSTING_RE = re.compile(r"^https://www\.tecnoempleo\.com/[\w%./-]{1,300}/rf-[0-9a-f]{8,40}$")
_MICHAEL_PAGE_POSTING_RE = re.compile(r"^/job-detail/[\w%-]{1,200}/ref/[\w-]{1,60}$")
_DMY_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")


# Names (English and local) of the countries these sources serve that ``COUNTRY_CODES`` does not list.
_COUNTRY_NAMES = {
    "uk": "gb", "great britain": "gb", "england": "gb", "france": "fr",
    "deutschland": "de", "italia": "it", "portugal": "pt", "ireland": "ie", "éire": "ie", "nederland": "nl",
    "the netherlands": "nl", "belgique": "be", "belgië": "be", "schweiz": "ch", "suisse": "ch", "polska": "pl",
    "österreich": "at", "sweden": "se", "sverige": "se", "denmark": "dk", "danmark": "dk", "finland": "fi",
    "suomi": "fi", "czech republic": "cz", "czechia": "cz", "romania": "ro", "luxembourg": "lu", "usa": "us",
    "united states of america": "us", "méxico": "mx", "brasil": "br", "japan": "jp",
}


def country_code(country: str) -> str:
    """The ISO alpha-2 code of the profile's home country (a name or a code), else ``""``."""
    value = (country or "").strip().lower()
    code = COUNTRY_CODES.get(value) or _COUNTRY_NAMES.get(value) or value
    return code if len(code) == 2 and code.isalpha() else ""


def michael_page_url(query: str, country: str) -> tuple[str, str] | None:
    """``(url, host)`` of Michael Page's listing for ``query`` in the home country, or ``None`` without a site."""
    host = MICHAEL_PAGE_HOSTS.get(country_code(country))
    if not host:
        return None
    slug = "-".join(normalize_text(query).split())
    return f"https://{host}/jobs/{quote(slug, safe='-')}", host


def _text(node) -> str:
    return " ".join(node.get_text(" ").split()) if node is not None else ""


def michael_page_rows(html: str, host: str) -> list[dict]:
    """Posting rows of a Michael Page listing page; the employer is the recruiter (clients are not named)."""
    soup = BeautifulSoup(html or "", "html.parser")
    rows = []
    for tile in soup.select("div.job-tile")[:MAX_TILES]:
        link = tile.select_one("div.job-title a[href]")
        href = str(link.get("href") or "") if link is not None else ""
        if not _MICHAEL_PAGE_POSTING_RE.match(href):
            continue
        rows.append({"title": _text(link), "company_name": "Michael Page", "url": urljoin(f"https://{host}", href),
                     "location": _text(tile.select_one("div.job-location")),
                     "description": _text(tile.select_one("div.job-summary")), "posted": ""})
    return rows


def tecnoempleo_url(query: str, country: str) -> tuple[str, str] | None:
    """``(url, host)`` of Tecnoempleo's listing for ``query``, asked only when the home country is its own (``es``)."""
    if country_code(country) != "es":
        return None
    return f"https://{TECNOEMPLEO_HOST}/ofertas-trabajo/?{urlencode({'te': query})}", TECNOEMPLEO_HOST


def tecnoempleo_early_career_urls(_level: str, country: str) -> list[tuple[str, str]]:
    """``(url, host)`` of each page of Tecnoempleo's listing of roles asking at most one year, keyword-free.

    Asked only when the home country is the site's own (``es``). Every row on the site is a tech role, and the
    caller keeps only the rows whose titles match the profile.
    """
    if country_code(country) != "es":
        return []
    return [(f"https://{TECNOEMPLEO_HOST}/ofertas-trabajo/?{urlencode({'ex': TECNOEMPLEO_EARLY_CAREER, 'pagina': page})}",
             TECNOEMPLEO_HOST) for page in range(1, TECNOEMPLEO_LEVEL_PAGES + 1)]


def _iso_date(day_month_year: str) -> str:
    match = _DMY_RE.search(day_month_year or "")
    if not match:
        return ""
    day, month, year = match.groups()
    try:
        return datetime(int(year), int(month), int(day)).date().isoformat()
    except ValueError:
        return ""


def tecnoempleo_rows(html: str) -> list[dict]:
    """Posting rows of a Tecnoempleo listing page."""
    soup = BeautifulSoup(html or "", "html.parser")
    rows = []
    for heading in soup.select("h3 a[href]")[:MAX_TILES]:
        url = str(heading.get("href") or "")
        if not _TECNOEMPLEO_POSTING_RE.match(url):
            continue
        tile = heading.find_parent("div", class_="col-10") or heading.parent
        company = tile.select_one("a.text-primary")
        place = tile.select_one("span.d-block b")
        dated = tile.select_one("span.d-block")
        rows.append({"title": str(heading.get("title") or _text(heading)), "company_name": _text(company),
                     "url": url, "location": _text(place), "description": _text(tile.select_one("span.hidden-md-down")),
                     "posted": _iso_date(_text(dated))})
    return rows


def amazon_jobs_url(query: str, country: str) -> tuple[str, str] | None:
    """``(url, host)`` of Amazon Jobs' search for ``query`` in the home country, or ``None`` without a country."""
    alpha3 = _ALPHA3.get(country_code(country))
    if not alpha3:
        return None
    params = urlencode({"base_query": query, "normalized_country_code[]": alpha3, "result_limit": MAX_TILES})
    return f"https://{AMAZON_JOBS_HOST}/en/search.json?{params}", AMAZON_JOBS_HOST


def _amazon_date(value: object) -> str:
    try:
        return datetime.strptime(str(value or "").strip(), "%B %d, %Y").date().isoformat()
    except ValueError:
        return ""


def amazon_jobs_rows(payload: object) -> list[dict]:
    """Posting rows of an Amazon Jobs ``search.json`` answer."""
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    rows = []
    for item in jobs if isinstance(jobs, list) else []:
        path = str(item.get("job_path") or "") if isinstance(item, dict) else ""
        if not path.startswith("/en/jobs/"):
            continue
        rows.append({"title": item.get("title"), "company_name": item.get("company_name") or "Amazon",
                     "url": f"https://{AMAZON_JOBS_HOST}{path}", "location": item.get("normalized_location"),
                     "description": item.get("description_short") or item.get("description"),
                     "posted": _amazon_date(item.get("posted_date"))})
    return rows
