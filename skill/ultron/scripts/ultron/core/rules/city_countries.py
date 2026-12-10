"""Major employer cities and the country each lies in, for locations that name a city but no country, the
countries of the upper-case three-letter codes that end a location entry ("Mohali, IND"), and the countries of the
state and province codes that end or lead one ("Buderim, QLD", "WA-Murdoch").

Only cities whose name points to one country in job postings are listed: names shared by well-known places in
other countries (Valencia, Santiago, Athens, Vancouver, Melbourne, Cambridge) are left out. Keys and values
(country names) are written the way ``normalize_text`` folds them: lower case, no accents.
"""

from __future__ import annotations

import re

CITY_COUNTRIES: dict[str, str] = {
    # Italy
    "milan": "italy", "milano": "italy", "rome": "italy", "roma": "italy", "turin": "italy", "torino": "italy",
    "bologna": "italy", "florence": "italy", "firenze": "italy",
    # France
    "paris": "france", "lyon": "france", "toulouse": "france", "marseille": "france", "lille": "france",
    "bordeaux": "france", "nantes": "france", "sophia antipolis": "france",
    # Germany
    "berlin": "germany", "munich": "germany", "munchen": "germany", "hamburg": "germany", "frankfurt": "germany",
    "cologne": "germany", "koln": "germany", "stuttgart": "germany", "dusseldorf": "germany",
    # Netherlands, Belgium, Luxembourg
    "amsterdam": "netherlands", "rotterdam": "netherlands", "the hague": "netherlands", "utrecht": "netherlands",
    "eindhoven": "netherlands", "brussels": "belgium", "bruxelles": "belgium", "antwerp": "belgium",
    "ghent": "belgium",
    # Portugal, Ireland, United Kingdom
    "lisbon": "portugal", "lisboa": "portugal", "porto": "portugal", "braga": "portugal",
    "dublin": "ireland", "cork": "ireland", "galway": "ireland",
    "london": "united kingdom", "manchester": "united kingdom", "edinburgh": "united kingdom",
    "glasgow": "united kingdom", "bristol": "united kingdom",
    # Central and northern Europe
    "zurich": "switzerland", "geneva": "switzerland", "lausanne": "switzerland", "basel": "switzerland",
    "vienna": "austria", "wien": "austria", "prague": "czech republic", "praha": "czech republic",
    "brno": "czech republic", "warsaw": "poland", "warszawa": "poland", "krakow": "poland", "wroclaw": "poland",
    "gdansk": "poland", "budapest": "hungary", "bucharest": "romania", "cluj-napoca": "romania",
    "copenhagen": "denmark", "stockholm": "sweden", "gothenburg": "sweden", "oslo": "norway",
    "helsinki": "finland", "tallinn": "estonia", "riga": "latvia", "vilnius": "lithuania",
    # Campaign E15: on-site rows in these cities reached a Spanish profile's shortlist.
    "malmo": "sweden", "uppsala": "sweden", "aarhus": "denmark", "heidelberg": "germany", "leipzig": "germany",
    "dresden": "germany", "nuremberg": "germany", "karlsruhe": "germany", "sofia": "bulgaria", "plovdiv": "bulgaria",
    "belgrade": "serbia", "zagreb": "croatia", "bratislava": "slovakia", "ljubljana": "slovenia",
    "thessaloniki": "greece", "limassol": "cyprus", "nicosia": "cyprus",
    # Elsewhere
    "bangalore": "india", "bengaluru": "india", "hyderabad": "india", "pune": "india", "mumbai": "india",
    "new delhi": "india", "gurgaon": "india", "gurugram": "india", "noida": "india", "chennai": "india",
    "doha": "qatar", "riyadh": "saudi arabia", "tel aviv": "israel", "tokyo": "japan", "seoul": "south korea",
    "toronto": "canada", "montreal": "canada", "mexico city": "mexico", "ciudad de mexico": "mexico",
    "sao paulo": "brazil", "buenos aires": "argentina", "bogota": "colombia", "kuwait city": "kuwait",
    "algiers": "algeria", "cairo": "egypt", "lagos": "nigeria", "nairobi": "kenya", "cape town": "south africa",
    "johannesburg": "south africa", "manila": "philippines", "jakarta": "indonesia", "kuala lumpur": "malaysia",
    # Malaysian employers list the state of their Klang Valley offices as the location ("Selangor").
    "selangor": "malaysia", "petaling jaya": "malaysia",
    "bangkok": "thailand", "ho chi minh city": "vietnam",
    # Campaign E15: on-site rows in these cities reached a Spanish profile's shortlist.
    "baku": "azerbaijan", "casablanca": "morocco", "rabat": "morocco", "taipei": "taiwan", "dubai": "united arab emirates",
    "abu dhabi": "united arab emirates", "istanbul": "turkey", "ankara": "turkey", "tunis": "tunisia",
    "almaty": "kazakhstan", "yerevan": "armenia", "karachi": "pakistan", "lahore": "pakistan", "shanghai": "china",
    "beijing": "china", "shenzhen": "china", "vladivostok": "russia", "moscow": "russia",
    "sao jose dos campos": "brazil", "minsk": "belarus",
    # A/B session rn1: Australian clinics of a UK employer's board reached a profile in England. Left out: Perth
    # (also in Scotland), Melbourne (also in Florida), Sydney (also in Nova Scotia), Newcastle (also in England) and
    # Victoria (also a state).
    "brisbane": "australia", "adelaide": "australia", "canberra": "australia",
    "gold coast": "australia", "sunshine coast": "australia", "hobart": "australia", "cairns": "australia",
    "townsville": "australia", "geelong": "australia", "wollongong": "australia", "parramatta": "australia",
    "joondalup": "australia", "toowoomba": "australia",
    # Canadian cities whose name points to Canada (London, Hamilton, Windsor and Kingston are left out).
    "calgary": "canada", "edmonton": "canada", "ottawa": "canada", "winnipeg": "canada", "mississauga": "canada",
}

# States that follow a city of the table above in a location entry ("Chennai, Tamil Nadu"; A/B session ab-sc2), with
# their country. A city is read through them only when both name the same country.
STATE_COUNTRIES: dict[str, str] = {
    "tamil nadu": "india", "karnataka": "india", "maharashtra": "india", "telangana": "india", "haryana": "india",
    "uttar pradesh": "india", "delhi": "india", "west bengal": "india", "gujarat": "india", "kerala": "india",
}

# ISO 3166 alpha-3 codes some boards put after the city ("Mohali, IND", "Hsinchu, TWN"; session ab-mat1). Values are
# spelled as ``COUNTRY_TERMS`` spells them. Only codes with no other reading in a location field are listed: "CAN",
# "AND" and "ARE" are words, "USA" is already a country term. Home-country codes that the hardcoded-bias test bans
# as profile vocabulary are left out: a home place is read from the city instead.
COUNTRY_CODES: dict[str, str] = {
    "IND": "india", "CHN": "china", "JPN": "japan", "TWN": "taiwan", "SGP": "singapore", "MYS": "malaysia",
    "THA": "thailand", "VNM": "vietnam", "PHL": "philippines", "IDN": "indonesia", "AUS": "australia",
    "NZL": "new zealand", "MEX": "mexico", "BRA": "brazil", "ARG": "argentina", "CHL": "chile", "COL": "colombia",
    "ISR": "israel", "SAU": "saudi arabia", "QAT": "qatar", "TUR": "turkey", "EGY": "egypt", "ZAF": "south africa",
    "NGA": "nigeria", "KEN": "kenya", "MAR": "morocco", "PAK": "pakistan", "GBR": "united kingdom",
    "DEU": "germany", "FRA": "france", "ITA": "italy", "PRT": "portugal", "NLD": "netherlands",
    "BEL": "belgium", "CHE": "switzerland", "AUT": "austria", "POL": "poland", "SWE": "sweden", "NOR": "norway",
    "DNK": "denmark", "FIN": "finland", "IRL": "ireland", "ROU": "romania", "HUN": "hungary", "GRC": "greece",
    "BGR": "bulgaria",
}
# The code after the last comma of one location entry, as written (upper case): "Mohali, IND". Bounded and linear.
_ENTRY_CODE_RE = re.compile(r",[ \t]*([A-Z]{3})[ \t]*$")
_ENTRY_SPLIT_RE = re.compile(r"[;|/\n]")


def coded_countries(fields: str) -> list[str]:
    """The countries of the ``COUNTRY_CODES`` codes ending the entries of a location field, in order."""
    found = (_ENTRY_CODE_RE.search(entry[:300]) for entry in _ENTRY_SPLIT_RE.split(fields or ""))
    codes = (match.group(1) for match in found if match)
    return list(dict.fromkeys(COUNTRY_CODES[code] for code in codes if code in COUNTRY_CODES))


# Upper-case state, territory and province codes that end a location entry ("Buderim, Sunshine Coast, QLD",
# "Sydney, NSW 2000"), and every country that reads the code as a place. Only codes whose every reading is listed are
# here: a code is a limit only when no reading is a home place. Left out: "SA" (also Saudi Arabia and Italian and
# other provinces), "AB" (also a Spanish province and a Swedish county), "NL", "SK" and "PE" (also country codes).
# US state codes are read in ``geography``; "WA" and "NT" are here because their second reading is Australia.
REGION_CODE_COUNTRIES: dict[str, tuple[str, ...]] = {
    "QLD": ("australia",), "NSW": ("australia",), "VIC": ("australia",), "TAS": ("australia",),
    "ACT": ("australia",),
    "WA": ("united states", "australia"), "NT": ("australia", "canada"),
    "ON": ("canada",), "QC": ("canada", "philippines"), "BC": ("canada", "mexico"), "MB": ("canada", "italy"),
    "NB": ("canada",), "NS": ("canada",), "YT": ("canada",),
}
# The Australian codes also read when they lead a dash-separated entry ("WA-Murdoch-Fiona Stanley Hospital"); a
# two-letter word such as "ON-SITE" never does.
_LEADING_CODES = frozenset({"QLD", "NSW", "VIC", "TAS", "ACT", "WA", "NT"})
# The code after the last comma of one entry, before an optional four-digit postcode ("NSW 2000"), or the code
# leading a dash-separated entry. Bounded and linear.
_ENTRY_REGION_CODE_RE = re.compile(r",[ \t]*([A-Z]{2,3})(?:[ \t]+\d{4})?[ \t]*$")
_LEADING_REGION_CODE_RE = re.compile(r"^[ \t]*([A-Z]{2,3})-[A-Za-z]")


def region_code_readings(fields: str) -> list[tuple[str, ...]]:
    """The countries each ``REGION_CODE_COUNTRIES`` code ending or leading an entry of a location field may name,
    one tuple per code, in order."""
    readings: list[tuple[str, ...]] = []
    for entry in _ENTRY_SPLIT_RE.split(fields or ""):
        entry = entry[:300]
        ending, leading = _ENTRY_REGION_CODE_RE.search(entry), _LEADING_REGION_CODE_RE.match(entry)
        code = ending.group(1) if ending else leading.group(1) if leading and leading.group(1) in _LEADING_CODES else ""
        if code in REGION_CODE_COUNTRIES:
            readings.append(REGION_CODE_COUNTRIES[code])
    return readings


def region_code_countries(fields: str) -> list[str]:
    """The countries of the codes of a location field that have a single reading ("Brisbane, QLD"), in order."""
    return list(dict.fromkeys(reading[0] for reading in region_code_readings(fields) if len(reading) == 1))


def region_code_limit(fields: str, homes: set[str], places: set[str]) -> str | None:
    """The country a location field's region codes limit it to, or ``None`` when a code may name a home place.

    ``homes`` are the profile's home places and ``places`` the countries the field names otherwise (its cities);
    a code with two readings ("WA") is read as the one those places or another code confirm, else as its first.
    """
    readings = region_code_readings(fields)
    if not readings or any(home in reading for reading in readings for home in homes) or places & homes:
        return None
    confirmed = places | {reading[0] for reading in readings if len(reading) == 1}
    first = readings[0]
    return next((country for country in first if country in confirmed), first[0])
