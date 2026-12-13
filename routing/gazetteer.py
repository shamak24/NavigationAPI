"""Offline city -> coordinate lookup built from US Census Gazetteer files.

The fuel price file has no coordinates and its addresses are highway exits
("I-44, EXIT 283 & US-69"), so each station is placed at its city's internal
point. This runs once at load time and makes no network calls.
"""

import csv
import difflib
import re
from pathlib import Path

_ABBREVIATIONS = {
    "ST": "SAINT",
    "STE": "SAINTE",
    "FT": "FORT",
    "MT": "MOUNT",
    "PT": "PORT",
}
_TRAILING_CODES = {"CDP", "CCD", "UT"}


def normalize(name: str) -> str:
    """Upper-case, strip punctuation and expand common abbreviations."""
    words = re.sub(r"[^A-Za-z0-9 ]+", " ", name.upper()).split()
    return " ".join(_ABBREVIATIONS.get(w, w) for w in words)


def _base_name(gazetteer_name: str) -> str:
    """'Abbeville city' -> 'Abbeville'; 'Prairie du Chien city' -> 'Prairie du
    Chien'; 'Nashville-Davidson metropolitan government (balance)' ->
    'Nashville-Davidson'; 'Foo CCD' -> 'Foo'.

    Census appends the legal/statistical area description in lower case, so
    trailing lower-case or parenthesised words are dropped. Lower-case words
    inside the name ("du", "of") are kept.
    """
    words = gazetteer_name.split()
    while words and (words[-1][0].islower() or words[-1].startswith("(")
                     or words[-1] in _TRAILING_CODES):
        words.pop()
    return " ".join(words)


def _aliases(name: str) -> list[str]:
    """Extra keys for consolidated cities: 'NASHVILLE DAVIDSON' -> 'NASHVILLE',
    'BOISE CITY' -> 'BOISE', 'MACON BIBB COUNTY' -> 'MACON'."""
    out = []
    for suffix in (" CITY", " COUNTY"):
        if name.endswith(suffix):
            out.append(name[: -len(suffix)])
    return out


class Gazetteer:
    def __init__(self, *paths: Path):
        # (state, normalized name) -> (lat, lng). Earlier files win, so pass
        # places before county subdivisions.
        self._index: dict[tuple[str, str], tuple[float, float]] = {}
        self._names_by_state: dict[str, list[str]] = {}
        self._aliases: dict[tuple[str, str], tuple[float, float]] = {}
        for path in paths:
            self._load(Path(path))
        self._finish()

    def _load(self, path: Path) -> None:
        with path.open(encoding="utf-8") as fh:
            reader = csv.reader(fh, delimiter="|")
            header = [h.strip() for h in next(reader)]
            i_state = header.index("USPS")
            i_name = header.index("NAME")
            i_lat = header.index("INTPTLAT")
            i_lng = header.index("INTPTLONG")
            for row in reader:
                base = _base_name(row[i_name])
                name = normalize(base)
                if not name:
                    continue
                coords = (float(row[i_lat]), float(row[i_lng].strip()))
                self._add((row[i_state], name), coords)
                alias_names = _aliases(name)
                if "-" in base:
                    alias_names.append(normalize(base.split("-")[0]))
                for alias in alias_names:
                    self._aliases.setdefault((row[i_state], alias), coords)

    def _add(self, key, coords) -> None:
        if key not in self._index:
            self._index[key] = coords
            self._names_by_state.setdefault(key[0], []).append(key[1])

    def _finish(self) -> None:
        # Aliases never override a real place of the same name.
        for key, coords in self._aliases.items():
            self._add(key, coords)
        self._aliases = {}

    def lookup(self, city: str, state: str) -> tuple[float, float] | None:
        name = normalize(city)
        hit = self._index.get((state, name))
        if hit:
            return hit
        close = difflib.get_close_matches(
            name, self._names_by_state.get(state, []), n=1, cutoff=0.85
        )
        return self._index[(state, close[0])] if close else None
