"""Major employer cities and the country each lies in, for locations that name a city but no country, the
countries of the upper-case three-letter codes that end a location entry ("Mohali, IND"), and the countries of the
state and province codes that end or lead one ("Buderim, QLD", "WA-Murdoch"), and the US state codes that end one
("Austin, TX"), plus country evidence from explicit postal formats.

Only cities whose name points to one country in job postings are listed: names shared by well-known places in
other countries (Valencia, Santiago, Athens, Vancouver, Melbourne, Cambridge) are left out. Keys and values
(country names) are written the way ``normalize_text`` folds them: lower case, no accents.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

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


# US places that name no country. State and territory codes after a comma, at the end of a location part
# ("Austin, TX", "Lewes, DE 19958"), are matched as written: "Co. Meath" and "CO. WESTMEATH" are Irish counties, and
# "MS Office" goes on with a word. Most codes are also a country code ("CA" Canada, "DE" Germany, "AR" Argentina) or
# a region code elsewhere ("PR" Parana, "DC" Bogota, "MI" Milan, "WA" Western Australia), so they only count before
# a ZIP code, and never when that country is a home place. The codes below have no such double reading and count on
# their own.
_US_STATE_CODES_ALONE = frozenset({
    "AK", "FL", "GU", "HI", "IA", "KS", "ND", "NH", "NJ", "NM", "NY", "OH", "OK", "TX", "WI", "WV", "WY",
})
_US_STATE_CODES = _US_STATE_CODES_ALONE | frozenset({
    "AK", "AL", "AR", "AZ", "CA", "CO", "CT", "DC", "DE", "FL", "GA", "GU", "HI", "IA", "ID", "IL", "IN", "KS",
    "KY", "LA", "MA", "MD", "ME", "MI", "MN", "MO", "MS", "MT", "NC", "ND", "NE", "NH", "NJ", "NM", "NV", "NY",
    "OH", "OK", "OR", "PA", "PR", "RI", "SC", "SD", "TN", "TX", "UT", "VA", "VT", "WA", "WI", "WV", "WY",
})
_ISO_COUNTRY_OF_STATE_CODE = {
    "AL": "albania", "AR": "argentina", "AZ": "azerbaijan", "CA": "canada", "CO": "colombia", "DE": "germany",
    "GA": "gabon", "ID": "indonesia", "IL": "israel", "IN": "india", "KY": "cayman islands", "LA": "laos",
    "MA": "morocco", "MD": "moldova", "ME": "montenegro", "MN": "mongolia", "MO": "macao", "MS": "montserrat",
    "MT": "malta", "NC": "new caledonia", "NE": "niger", "PA": "panama", "SC": "seychelles", "SD": "sudan",
    "TN": "tunisia", "VA": "vatican city",
}
# Codes that are also a region of another country: Italian provinces ("Milano, MI 20121" has a five-digit postal
# code too), Brazilian states, Indian states, Dutch provinces, Bogota D.C. and Western Australia. Such a code
# never counts when that country is a home place, even one of the codes that otherwise count on their own.
_US_CODE_OTHER_REGIONS: dict[str, frozenset[str]] = {
    code: frozenset(countries) for code, countries in {
        "AL": ("italy", "brazil", "brasil"), "AR": ("italy", "india"), "CA": ("italy",),
        "CO": ("italy",), "CT": ("italy",), "GA": ("india",), "MA": ("brazil", "brasil"),
        "ME": ("italy",), "MI": ("italy",), "MN": ("italy", "india"), "MO": ("italy",),
        "MS": ("italy", "brazil", "brasil"), "MT": ("italy", "brazil", "brasil"), "OR": ("italy", "india"),
        "PA": ("italy", "brazil", "brasil"), "PR": ("italy", "brazil", "brasil"), "RI": ("italy",),
        "SC": ("brazil", "brasil"), "TN": ("italy", "india"), "UT": ("india",), "VA": ("italy",),
        "VT": ("italy",), "DC": ("colombia",), "WA": ("australia",),
        # Dutch provinces (Noord-Holland, Flevoland): "Amsterdam, NH" is at home for a Netherlands profile.
        "NH": ("netherlands",), "FL": ("netherlands",),
    }.items()
}
_WORK_MODE_SUFFIX = r"(?i:(?:fully[ \t]+)?remote|hybrid|on[ \t-]?site)"
_US_STATE_CODE_AT_END = re.compile(
    r",[ \t]*([A-Z]{2})([ \t]+\d{5}(?:-\d{4})?)?"
    rf"(?=(?:[ \t]*[-\u2013\u2014][ \t]*{_WORK_MODE_SUFFIX}|[ \t]*\({_WORK_MODE_SUFFIX}\))?[ \t]*(?:$|[;|/\n]))",
    re.MULTILINE,
)


def us_state_code_matches(
    text: str, homes: Iterable[str] = (), *, plausible: Iterable[str] | None = None
) -> Iterator[re.Match[str]]:
    """The US state codes ending a location part of ``text`` that place it in the US, in order (see above).

    ``homes`` are the profile's home places: a code that may name one of them never counts. With ``plausible``
    (the countries a posting may lie in, such as the EU), a code with no ZIP code counts too when no other reading
    of it is plausible: "Lafayette, IN" is outside the EU whether it means Indiana or India.
    """
    homes, plausible = set(homes), set(plausible or ())
    for match in _US_STATE_CODE_AT_END.finditer(text or ""):
        if _code_reads_as_us(match.group(1), bool(match.group(2)), homes, plausible):
            yield match


def _code_reads_as_us(code: str, has_zip: bool, homes: set[str], plausible: set[str]) -> bool:
    regions = _US_CODE_OTHER_REGIONS.get(code, frozenset())
    if code in _US_STATE_CODES_ALONE:
        return not regions & homes
    readings = {_ISO_COUNTRY_OF_STATE_CODE.get(code), *regions} - {None}
    if code not in _US_STATE_CODES or readings & homes:
        return False
    return has_zip or bool(plausible and not readings & plausible)


_US_ZIP = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")
_US_ZIP_PLUS_FOUR = re.compile(r"[0-9]{5}-[0-9]{4}")
_INDIAN_PIN = re.compile(r"[1-9][0-9]{5}")
_PLACE_ALTERNATIVE_OR_EXCLUSION = re.compile(r"\b(?:or|and|except|exclud(?:e|es|ing)|outside)\b", re.IGNORECASE)


def structured_postal_country(location: str) -> str | None:
    """Read an unambiguous country from one comma-separated postal location."""
    if len(location) > 300 or _ENTRY_SPLIT_RE.search(location):
        return None
    city, *parts = (part.strip() for part in location.split(","))
    if not city or not any(char.isalpha() for char in city) or _PLACE_ALTERNATIVE_OR_EXCLUSION.search(city):
        return None
    match parts:
        case ["IN", pin] if _INDIAN_PIN.fullmatch(pin):
            return "india"  # Indiana cannot have a six-digit PIN.
        case [state, "US"] if state in _US_STATE_CODES:
            return "united states"
        case [state, "US", zip_code] if state in _US_STATE_CODES and _US_ZIP.fullmatch(zip_code):
            return "united states"
        case [state, zip_code] if state in _US_STATE_CODES and _US_ZIP_PLUS_FOUR.fullmatch(zip_code):
            return "united states"  # An ordinary five-digit code can be European.
    return None
