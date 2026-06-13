"""
Hurricane track ingestion — NOAA HURDAT2 best-track data for the Atlantic and
East/Central Pacific basins (the two basins that affect the US). HURDAT2 is a
plain-text best-track archive: a header line per storm (id, name, #points)
followed by one line per 6-hourly fix (date, time, status, lat, lon, max wind…).

We keep storms from 2000 onward and store one row per storm with the whole track
as a JSONB array of [lon, lat, t_hours, wind_kt, cat] points, where t_hours is
hours since Jan 1 of that season (a shared clock so the map can animate a whole
season) and cat is the Saffir-Simpson step (0=TD, 1=TS, 2..6 = Cat 1..5).

Builds the `hurricanes` table (storm_id, name, year, basin, max_wind, max_cat,
npts, track). Indexed by year.

Usage:
    uv run python scripts/ingest_hurricanes.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import datetime as dt
import json
import os
import pathlib

import requests
from sqlalchemy import create_engine, text


def _load_dotenv():
    env = pathlib.Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://geo:geo@localhost:5432/geo"
)

# (basin label, HURDAT2 file). Atlantic file includes the 2024 season; the
# East/Central Pacific file currently ends at 2023.
SOURCES = [
    ("Atlantic", "https://www.nhc.noaa.gov/data/hurdat/hurdat2-1851-2024-040425.txt"),
    ("E. Pacific", "https://www.nhc.noaa.gov/data/hurdat/hurdat2-nepac-1949-2023-042624.txt"),
]
UA = {"User-Agent": "almanac/1.0"}
MIN_YEAR = 2000


def _cat(wind: int | None) -> int:
    """Saffir-Simpson step from max sustained wind (knots)."""
    if wind is None or wind < 34:
        return 0          # tropical depression
    if wind < 64:
        return 1          # tropical storm
    if wind < 83:
        return 2          # Cat 1
    if wind < 96:
        return 3          # Cat 2
    if wind < 113:
        return 4          # Cat 3
    if wind < 137:
        return 5          # Cat 4
    return 6              # Cat 5


def _coord(tok: str) -> float:
    """'28.0N' -> 28.0, '94.8W' -> -94.8."""
    tok = tok.strip()
    val = float(tok[:-1])
    return -val if tok[-1] in ("W", "S") else val


def parse(basin: str, body: str) -> list[dict]:
    storms: list[dict] = []
    lines = [ln for ln in body.splitlines() if ln.strip()]
    i = 0
    while i < len(lines):
        head = [c.strip() for c in lines[i].split(",")]
        storm_id, name, npts = head[0], head[1], int(head[2])
        year = int(storm_id[-4:])
        season_start = dt.datetime(year, 1, 1)
        pts = []
        for j in range(1, npts + 1):
            f = [c.strip() for c in lines[i + j].split(",")]
            when = dt.datetime.strptime(f[0] + f[1], "%Y%m%d%H%M")
            lat, lon = _coord(f[4]), _coord(f[5])
            wind = int(f[6]) if f[6] not in ("", "-999") else None
            t_hours = round((when - season_start).total_seconds() / 3600.0, 1)
            pts.append([round(lon, 2), round(lat, 2), t_hours, wind or 0, _cat(wind)])
        i += npts + 1
        if year < MIN_YEAR or len(pts) < 2:
            continue
        winds = [p[3] for p in pts]
        storms.append({
            "storm_id": storm_id, "name": name.title() if name != "UNNAMED" else "Unnamed",
            "year": year, "basin": basin, "max_wind": max(winds),
            "max_cat": max(p[4] for p in pts), "npts": len(pts), "track": pts,
        })
    print(f"  {basin}: {len(storms)} storms (>= {MIN_YEAR})")
    return storms


def main():
    engine = create_engine(DATABASE_URL)
    rows: list[dict] = []
    for basin, url in SOURCES:
        r = requests.get(url, headers=UA, timeout=90)
        r.raise_for_status()
        rows += parse(basin, r.text)

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS hurricanes"))
        conn.execute(text("""
            CREATE TABLE hurricanes (
              storm_id text, name text, year int, basin text,
              max_wind int, max_cat int, npts int, track jsonb)"""))
        conn.execute(
            text("""INSERT INTO hurricanes
                    (storm_id, name, year, basin, max_wind, max_cat, npts, track)
                    VALUES (:storm_id, :name, :year, :basin, :max_wind, :max_cat, :npts, :track)"""),
            [{**s, "track": json.dumps(s["track"])} for s in rows])
        conn.execute(text("CREATE INDEX hurricanes_year_idx ON hurricanes (year)"))
        # A LineString geometry of each track, for spatial "storms that crossed
        # <region>" queries (ST_Intersects against state/county polygons).
        conn.execute(text("ALTER TABLE hurricanes ADD COLUMN track_geom geometry(LineString, 4326)"))
        conn.execute(text("""
            UPDATE hurricanes SET track_geom = (
              SELECT ST_MakeLine(ARRAY(
                SELECT ST_SetSRID(ST_MakePoint((p->>0)::float, (p->>1)::float), 4326)
                FROM jsonb_array_elements(track) AS p))
            ) WHERE jsonb_array_length(track) >= 2"""))
        conn.execute(text("CREATE INDEX hurricanes_geom_idx ON hurricanes USING GIST (track_geom)"))

    yrs = sorted({s["year"] for s in rows})
    print(f"-> loaded 'hurricanes' ({len(rows)} storms across {yrs[0]}–{yrs[-1]})")


if __name__ == "__main__":
    main()
