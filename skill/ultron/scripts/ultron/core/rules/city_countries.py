"""Major employer cities and the country each lies in, for locations that name a city but no country.

Only cities whose name points to one country in job postings are listed: names shared by well-known places in
other countries (Valencia, Santiago, Athens, Vancouver, Melbourne, Cambridge) are left out. Keys and values
(country names) are written the way ``normalize_text`` folds them: lower case, no accents.
"""

from __future__ import annotations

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
