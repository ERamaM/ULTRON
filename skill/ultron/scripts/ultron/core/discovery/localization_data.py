"""Offline market aliases, job intent and role vocabulary for localized web queries."""

LANGUAGES = ("en", "es", "de", "fr", "pt", "it")

# Market groups pair the preferred search name with whole-term aliases.
REGIONS = {
    "es": (
        ("España", ("Spain", "España")),
        ("Galicia", ("Galicia",)), ("Madrid", ("Madrid",)), ("Barcelona", ("Barcelona",)),
        ("Valencia", ("Valencia",)), ("Sevilla", ("Seville", "Sevilla")), ("Bilbao", ("Bilbao",)),
        ("Andalucía", ("Andalusia", "Andalucía")), ("Cataluña", ("Catalonia", "Cataluña", "Catalunya")),
        ("México", ("Mexico", "México")), ("Latinoamérica", ("LATAM", "Latin America", "Latinoamérica")),
        ("Argentina", ("Argentina",)), ("Colombia", ("Colombia",)), ("Chile", ("Chile",)),
        ("Perú", ("Peru",)), ("Uruguay", ("Uruguay",)), ("Costa Rica", ("Costa Rica",)),
    ),
    "de": (
        ("Deutschland", ("Germany", "Deutschland")), ("Österreich", ("Austria", "Österreich")),
        ("Schweiz", ("Switzerland", "Schweiz")), ("DACH", ("DACH",)),
        ("Berlin", ("Berlin",)), ("München", ("Munich", "München")),
        ("Zürich", ("Zurich",)), ("Wien", ("Vienna", "Wien")),
    ),
    "fr": (
        ("France", ("France",)), ("Belgique", ("Belgium", "Belgique")),
        ("Paris", ("Paris",)), ("Lyon", ("Lyon",)),
    ),
    "pt": (
        ("Portugal", ("Portugal",)), ("Brasil", ("Brazil", "Brasil")),
        ("Lisboa", ("Lisbon", "Lisboa")), ("São Paulo", ("São Paulo",)),
    ),
    "it": (
        ("Italia", ("Italy", "Italia")), ("Milano", ("Milan", "Milano")), ("Roma", ("Rome", "Roma")),
    ),
}

SEARCH_TERMS = {
    "en": ("remote", "(jobs OR careers OR apply)", "Europe"),
    "es": ("remoto", "(empleo OR ofertas OR vacantes OR trabajo)", "Europa"),
    "de": ("remote", "(stellenangebote OR jobs OR karriere)", "Europa"),
    "fr": ("télétravail", "(emploi OR recrutement OR offres)", "Europe"),
    "pt": ("remoto", "(vagas OR emprego)", "Europa"),
    "it": ("remoto", "(lavoro OR offerte OR posizioni)", "Europa"),
}

# The hosts postings live on, not the vendors' own sites: Personio boards are "<board>.jobs.personio.de" or ".com",
# and a Factorial careers site redirects to its home-country domain ("<board>.factorial.es"), or to "factorial.com"
# without one (session ab-fin7: "site:personio.de" and "site:factorialhr.com" searched the vendors' marketing sites).
FACTORIAL_HOST = "factorial.com"
LOCAL_ATS = (
    FACTORIAL_HOST, "jobs.personio.de", "jobs.personio.com", "teamtailor.com", "recruitee.com",
    "myworkdayjobs.com", "boards.greenhouse.io",
    "jobs.ashbyhq.com", "jobs.lever.co",
)
# The Factorial careers domain of a query language's market, where one is known from live postings.
FACTORIAL_MARKET_HOSTS = {"es": "factorial.es"}

# Cells are in es, de, fr, pt, it order. Domains include their natural attachment where needed.
HEADS = {
    "engineer": ("Ingeniero", "Ingenieur", "Ingénieur", "Engenheiro", "Ingegnere"),
    "developer": ("Desarrollador", "Entwickler", "Développeur", "Desenvolvedor", "Sviluppatore"),
    "scientist": ("Científico", "Wissenschaftler", "Scientifique", "Cientista", "Scienziato"),
    "analyst": ("Analista", "Analyst", "Analyste", "Analista", "Analista"),
    "specialist": ("Especialista", "Spezialist", "Spécialiste", "Especialista", "Specialista"),
    "researcher": ("Investigador", "Forscher", "Chercheur", "Pesquisador", "Ricercatore"),
    "technician": ("Técnico", "Techniker", "Technicien", "Técnico", "Tecnico"),
    "architect": ("Arquitecto", "Architekt", "Architecte", "Arquiteto", "Architetto"),
    "consultant": ("Consultor", "Berater", "Consultant", "Consultor", "Consulente"),
    # "Controlador" also means a device driver or game controller; job ads in Spanish and Portuguese say "Controller".
    "controller": ("Controller", "Controller", "Contrôleur", "Controller", "Controller"),
    "nurse": ("Enfermero", "Pflegefachkraft", "Infirmier", "Enfermeiro", "Infermiere"),
}

DOMAINS = {
    "product development": ("de Desarrollo de Producto", "für Produktentwicklung", "en développement de produits", "de Desenvolvimento de Produto", "per lo sviluppo prodotto"),
    "research and development": ("de I+D", "für Forschung und Entwicklung", "en R&D", "de P&D", "di ricerca e sviluppo"),
    "research and development process": ("de Procesos I+D", "für F&E-Prozesse", "procédés R&D", "de Processos de P&D", "di processo R&S"),
    "process": ("de Procesos", "für Verfahrenstechnik", "procédés", "de Processos", "di processo"),
    "materials": ("de Materiales", "für Werkstoffe", "matériaux", "de Materiais", "dei materiali"),
    "quality": ("de Calidad", "für Qualität", "qualité", "de Qualidade", "della qualità"),
    "manufacturing": ("de Fabricación", "für Fertigung", "de fabrication", "de Manufatura", "di produzione"),
    "operations": ("de Operaciones", "für Betriebsabläufe", "des opérations", "de Operações", "delle operazioni"),
    "supply chain": ("de Cadena de Suministro", "für Lieferketten", "de la chaîne logistique", "de Cadeia de Suprimentos", "della catena di approvvigionamento"),
    "finance": ("Financiero", "für Finanzen", "financier", "Financeiro", "finanziario"),
    "fp&a": ("de Planificación Financiera", "für Finanzplanung", "en planification financière", "de Planejamento Financeiro", "di pianificazione finanziaria"),
    "accounting": ("de Contabilidad", "für Buchhaltung", "comptable", "de Contabilidade", "contabile"),
    "data": ("de Datos", "für Daten", "de données", "de Dados", "dei dati"),
    "machine learning": ("de Aprendizaje Automático", "für maschinelles Lernen", "en apprentissage automatique", "de Aprendizado de Máquina", "di apprendimento automatico"),
    "artificial intelligence": ("de Inteligencia Artificial", "für künstliche Intelligenz", "en intelligence artificielle", "de Inteligência Artificial", "di intelligenza artificiale"),
    "software": ("de Software", "für Software", "logiciel", "de Software", "del software"),
    "backend": ("Backend", "für Backend", "backend", "Backend", "backend"),
    "full-stack": ("Full Stack", "für Full Stack", "full stack", "Full Stack", "full stack"),
    "clinical": ("Clínico", "für klinische Arbeit", "clinique", "Clínico", "clinico"),
}

DOMAIN_ALIASES = {
    "r&d": "research and development", "r&d process": "research and development process",
    "process r&d": "research and development process", "financial": "finance",
    "ai": "artificial intelligence", "ml": "machine learning", "full stack": "full-stack",
}

# ISO 3166 codes of country names, for APIs that take the code (Adzuna's path takes "es").
COUNTRY_CODES = {
    "united kingdom": "gb", "united states": "us", "austria": "at", "australia": "au", "belgium": "be",
    "brazil": "br", "canada": "ca", "switzerland": "ch", "germany": "de", "spain": "es", "france": "fr",
    "india": "in", "italy": "it", "mexico": "mx", "netherlands": "nl", "new zealand": "nz", "poland": "pl",
    "singapore": "sg", "south africa": "za",
}

# Vacancy path segments for employer catalogues and possible employer details in search results. No job title or location is inferred here.
VACANCY_PATH_SEGMENTS = frozenset({
    "vacante", "vacantes", "empleos", "ofertas-de-empleo", "oferta-de-trabajo", "ofertas-de-trabajo",
    "stellen", "stelle", "stellenangebot", "stellenangebote", "offene-stellen", "karriere",
    "offre-emploi", "offres-emploi", "emplois", "postes", "vaga", "vagas", "vagas-de-emprego",
    "offerte-di-lavoro", "posizioni-aperte", "vacature", "vacatures", "lediga-jobb",
})

# Explicit application actions on a vacancy page. Generic "apply" can be part of a disclaimer.
APPLICATION_ACTIONS = (
    "apply for this job", "apply for this position", "apply for this role", "apply for the position",
    "submit your application", "send your application", "start application",
    "solicitar este empleo", "enviar candidatura", "enviar mi candidatura", "postularme a esta oferta",
    "jetzt bewerben", "online bewerben", "bewerben sie sich", "bewirb dich", "bewerbung einreichen",
    "postuler à cette offre", "déposer ma candidature", "envoyer ma candidature",
    "candidatar-se à vaga", "candidati ora", "solliciteer direct", "solliciteer nu",
)

# ISO 3166-1 codes of the country names a profile may use, as the public posting index stores them.
ISO_COUNTRIES = {
    "argentina": "AR", "australia": "AU", "austria": "AT", "belgium": "BE", "bolivia": "BO", "brasil": "BR",
    "brazil": "BR", "bulgaria": "BG", "canada": "CA", "chile": "CL", "china": "CN", "colombia": "CO",
    "costa rica": "CR", "croatia": "HR", "cyprus": "CY", "czech republic": "CZ", "czechia": "CZ", "denmark": "DK",
    "deutschland": "DE", "dominican republic": "DO", "ecuador": "EC", "egypt": "EG", "espana": "ES", "estonia": "EE",
    "finland": "FI", "france": "FR", "germany": "DE", "greece": "GR", "guatemala": "GT", "holland": "NL",
    "hong kong": "HK", "hungary": "HU", "iceland": "IS", "india": "IN", "indonesia": "ID", "ireland": "IE",
    "israel": "IL", "italy": "IT", "japan": "JP", "kenya": "KE", "latvia": "LV", "lithuania": "LT", "luxembourg": "LU",
    "malaysia": "MY", "malta": "MT", "mexico": "MX", "morocco": "MA", "netherlands": "NL", "new zealand": "NZ",
    "nigeria": "NG", "norway": "NO", "pakistan": "PK", "panama": "PA", "paraguay": "PY", "peru": "PE",
    "philippines": "PH", "poland": "PL", "portugal": "PT", "romania": "RO", "saudi arabia": "SA", "serbia": "RS",
    "singapore": "SG", "slovakia": "SK", "slovenia": "SI", "south africa": "ZA", "south korea": "KR", "spain": "ES",
    "sweden": "SE", "switzerland": "CH", "taiwan": "TW", "thailand": "TH", "turkey": "TR", "ukraine": "UA",
    "united arab emirates": "AE", "united kingdom": "GB", "united states": "US", "uruguay": "UY", "vietnam": "VN",
}
