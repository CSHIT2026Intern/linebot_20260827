import os, difflib
from db_query import get_locations, REGION_MAP

# small synonyms map
SYNONYMS = {
    '北台': '北部',
    '北臺灣': '北部',
    '北台灣': '北部',
    '中台灣': '中部',
    '南台灣': '南部',
}

# simple Traditional<->Simplified mapping for a few chars (extend as needed)
SIMP_TRAD = {
    '台': '台',
    '臺': '台',
}

_locations_index = None


def build_index():
    global _locations_index
    if _locations_index is None:
        locs = get_locations()
        # normalize: remove whitespace
        normed = [l.replace(' ', '').replace('\u3000','') for l in locs]
        _locations_index = list(dict.fromkeys(normed))
    return _locations_index


def normalize_input(txt: str) -> str:
    t = txt.strip()
    # apply synonyms
    for k,v in SYNONYMS.items():
        if k in t:
            t = t.replace(k, v)
    # basic simplification (臺->台)
    for k,v in SIMP_TRAD.items():
        t = t.replace(k, v)
    return t


def match_location(user_txt: str, n=3):
    """Try to match user input to known locations. Returns list of candidates.
    """
    build_index()
    t = normalize_input(user_txt)

    # region keyword handling: if user asked for '北部' etc., expand to cities
    if t in REGION_MAP:
        cities = REGION_MAP[t]
        candidates = [loc for loc in _locations_index if any(c in loc for c in cities)]
        return candidates[:n]

    # exact substring match first
    candidates = [loc for loc in _locations_index if t in loc]
    if candidates:
        return candidates[:n]
    # fuzzy match using difflib
    matches = difflib.get_close_matches(t, _locations_index, n, cutoff=0.6)
    return matches
