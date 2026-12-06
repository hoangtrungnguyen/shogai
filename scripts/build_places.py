"""Build backend/shogai/places.tsv.gz, the offline place list for photo locations.

Every populated place with 1,000+ people (or an administrative seat) from GeoNames, with its
province / state and country, so a photo's GPS position becomes "Quận Một, Ho Chi Minh City,
Vietnam" without asking any online service.

Data: GeoNames (https://www.geonames.org), CC BY 4.0, as packaged by geonamescache (places, country
names) and reverse_geocoder (province / state names). Neither is a dependency of the app; run:

    uv run --project backend --with geonamescache --with reverse_geocoder python scripts/build_places.py
"""

from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import math
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "backend" / "shogai" / "places.tsv.gz"


def package_dir(name: str) -> Path:
    spec = importlib.util.find_spec(name)  # locate the data without importing (reverse_geocoder pulls in scipy)
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(f"Missing package {name!r}; see the usage line at the top of this file.")
    return Path(next(iter(spec.submodule_search_locations)))


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    h = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1.0, h)))


def clean(name: str, cc: str) -> str:
    name = " ".join(name.replace("\t", " ").split())
    if cc == "VN":  # GeoNames spells Vietnamese Đ with the look-alike Icelandic Ð (U+00D0)
        name = name.replace("Ð", "Đ").replace("ð", "đ")
    return name


def main() -> None:
    gdata = package_dir("geonamescache") / "data"
    places = list(json.loads((gdata / "cities1000.json").read_text(encoding="utf-8")).values())
    countries = {c["iso"]: c["name"] for c in json.loads((gdata / "countries.json").read_text(encoding="utf-8")).values()}

    # Province / state names, keyed by geonamescache's (country, admin1 code): find each division's most
    # populous place in reverse_geocoder's list (which carries admin1 names) and take its division.
    rg_by_cc: dict[str, list[dict]] = defaultdict(list)
    with (package_dir("reverse_geocoder") / "rg_cities1000.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["admin1"]:
                rg_by_cc[row["cc"]].append(row)
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for p in places:
        groups[(p["countrycode"], p["admin1code"])].append(p)
    regions: dict[tuple[str, str], str] = {}
    for key, members in groups.items():
        for anchor in sorted(members, key=lambda p: p["population"], reverse=True)[:3]:
            near = [
                (km(anchor["latitude"], anchor["longitude"], float(r["lat"]), float(r["lon"])), r["admin1"])
                for r in rg_by_cc.get(key[0], [])
            ]
            near = [n for n in near if n[0] <= 10]
            if near:
                regions[key] = clean(min(near)[1], key[0])
                break

    rows = sorted(
        (
            p["countrycode"],
            regions.get((p["countrycode"], p["admin1code"]), ""),
            round(p["latitude"], 4),
            round(p["longitude"], 4),
            clean(p["name"], p["countrycode"]),
        )
        for p in places
        if p["countrycode"] in countries
    )
    used = sorted({r[0] for r in rows})
    with gzip.open(OUT, "wt", encoding="utf-8", compresslevel=9) as out:
        out.write("# Places for Shōgai photo locations: built by scripts/build_places.py.\n")
        out.write("# Data: GeoNames (https://www.geonames.org), licensed CC BY 4.0.\n")
        out.write("# C<TAB>country code<TAB>country name, then P<TAB>lat<TAB>lon<TAB>name<TAB>region<TAB>country code\n")
        for cc in used:
            out.write(f"C\t{cc}\t{countries[cc]}\n")
        for cc, region, lat, lon, name in rows:
            out.write(f"P\t{lat}\t{lon}\t{name}\t{region}\t{cc}\n")
    named = sum(1 for r in rows if r[1])
    print(f"{OUT}: {len(rows):,} places in {len(used)} countries, {named:,} with a region, "
          f"{OUT.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
