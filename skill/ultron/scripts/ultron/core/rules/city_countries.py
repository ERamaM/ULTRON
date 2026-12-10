"""Major employer cities and the country each lies in, for locations that name a city but no country, and the
countries of the upper-case three-letter codes that end a location entry ("Mohali, IND").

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
    "sao jose dos campos": "brazil",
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
