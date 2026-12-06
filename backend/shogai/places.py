"""Offline reverse geocoding: a GPS position becomes the nearest place name, with no network call.

places.tsv.gz lists about 170,000 populated places (1,000+ people, or an administrative seat) with
their province / state and country. Data: GeoNames (https://www.geonames.org), CC BY 4.0; rebuild it
with scripts/build_places.py.
"""

from __future__ import annotations

import gzip
import math
import re
import sys
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PLACES_FILE = Path(__file__).with_name("places.tsv.gz")
NEAR_KM = 15  # farther than this from the nearest place: "about 21 km from …"
MAX_KM = 150  # farther than this (open sea, wilderness): no place name

Cell = tuple[int, int]
Row = tuple[float, float, str, str, str]  # lat, lon, name, region, country code


@dataclass(frozen=True)
class Place:
    name: str
    region: str
    country: str
    distance_km: float

    @property
    def label(self) -> str:
        """"Quận Một, Ho Chi Minh City, Vietnam": the region is left out when it repeats the name."""
        parts = [self.name]
        if self.region and _key(self.region) != _key(self.name):
            parts.append(self.region)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)

    def describe(self) -> str:
        if self.distance_km <= NEAR_KM:
            return self.label
        return f"about {round(self.distance_km)} km from {self.label}"


def _key(text: str) -> str:
    """Compare names loosely: "Ha Noi" = "Hanoi", "Đà Nẵng" = "Da Nang City"."""
    text = unicodedata.normalize("NFKD", text.replace("Đ", "D").replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"\b(city|thanh pho|tinh|province|prefecture)\b", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    h = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1.0, h)))


def _cell(lat: float, lon: float) -> Cell:
    return math.floor(lat), math.floor(lon)


@lru_cache(maxsize=1)
def _index() -> tuple[dict[Cell, list[Row]], dict[str, str]]:
    """The place list in 1° grid cells (loaded once, ~0.5 s)."""
    grid: dict[Cell, list[Row]] = {}
    countries: dict[str, str] = {}
    with gzip.open(PLACES_FILE, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("P\t"):
                _, lat_s, lon_s, name, region, cc = line.rstrip("\n").split("\t")
                lat, lon = float(lat_s), float(lon_s)
                grid.setdefault(_cell(lat, lon), []).append((lat, lon, name, sys.intern(region), sys.intern(cc)))
            elif line.startswith("C\t"):
                _, cc, country = line.rstrip("\n").split("\t")
                countries[cc] = country
    return grid, countries


def nearest_place(lat: float, lon: float) -> Place | None:
    """The populated place nearest to a position, or None when nothing lies within MAX_KM."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    grid, countries = _index()
    ci, cj = _cell(lat, lon)
    best: tuple[float, Row] | None = None
    for ring in range(3):  # the 3x3 cells around the position, then wider rings while nothing is found
        for i in range(ci - ring, ci + ring + 1):
            for j in range(cj - ring, cj + ring + 1):
                if max(abs(i - ci), abs(j - cj)) != ring:
                    continue  # inner cells were searched in an earlier ring
                for row in grid.get((i, (j + 180) % 360 - 180), ()):
                    d = _km(lat, lon, row[0], row[1])
                    if best is None or d < best[0]:
                        best = (d, row)
        if best is not None and ring >= 1:
            break
    if best is None or best[0] > MAX_KM:
        return None
    d, (_, _, name, region, cc) = best
    return Place(name=name, region=region, country=countries.get(cc, cc), distance_km=d)
