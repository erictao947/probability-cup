"""Team-name normalization across sources (ESPN vs eloratings vs Wikipedia).

Different sources spell teams differently ("USA" / "United States",
"South Korea" / "Korea Republic", "Ivory Coast" / "Côte d'Ivoire").
normalize() maps every variant to ONE canonical name so lookups never miss.
"""

import unicodedata

_ALIASES = {
    "usa": "United States",
    "united states of america": "United States",
    "korea republic": "South Korea",
    "republic of korea": "South Korea",
    "korea dpr": "North Korea",
    "ivory coast": "Ivory Coast",
    "cote d'ivoire": "Ivory Coast",
    "cote divoire": "Ivory Coast",
    "iran": "Iran",
    "ir iran": "Iran",
    "czechia": "Czech Republic",
    "turkiye": "Turkey",
    "cabo verde": "Cape Verde",
    "cape verde islands": "Cape Verde",
    "china pr": "China",
    "congo dr": "DR Congo",
    "dr congo": "DR Congo",
    "democratic republic of the congo": "DR Congo",
    "curacao": "Curaçao",
    "bosnia-herzegovina": "Bosnia and Herzegovina",
    "bosnia & herzegovina": "Bosnia and Herzegovina",
    "trinidad & tobago": "Trinidad and Tobago",
    "uae": "United Arab Emirates",
    "saudi": "Saudi Arabia",
    "new zealand": "New Zealand",
}


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


def normalize(name: str) -> str:
    """Return canonical team name for any source's spelling."""
    if not name:
        return ""
    key = _strip_accents(name).strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    # try without accents against alias keys built from accented names
    return name.strip()


def same_team(a: str, b: str) -> bool:
    na, nb = normalize(a), normalize(b)
    if na == nb:
        return True
    # accent-insensitive last resort
    return _strip_accents(na).lower() == _strip_accents(nb).lower()
