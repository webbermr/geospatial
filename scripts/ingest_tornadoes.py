"""
Tornado ingestion — NOAA SPC tornado database (1950–2023). Each tornado has a
start point, an (often) end point, an (E)F-scale rating, path length/width, and
casualty counts. We store every tornado with a start→end track and t_hours
(hours since Jan 1 of its year) so the map can animate a season filling up.

Builds `tornadoes` (id, yr, date, mag, st, fat, inj, len_mi, wid_yd, slat, slon,
elat, elon, t_hours, geom). mag is the (E)F scale 0–5 (-9 = unknown). geom is a
LineString (start→end) or a Point when no end was recorded; GiST-indexed.

Usage:
    uv run python scripts/ingest_tornadoes.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import datetime as dt
import io
import os
import pathlib

import pandas as pd
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.types import BigInteger, Float, Integer, Text, TIMESTAMP

URL = "https://www.spc.noaa.gov/wcm/data/1950-2023_actual_tornadoes.csv"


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


def main():
    r = requests.get(URL, headers={"User-Agent": "almanac/1.0"}, timeout=120)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text), dtype=str)

    rows = []
    for t in df.itertuples(index=False):
        try:
            yr = int(t.yr)
            slat, slon = float(t.slat), float(t.slon)
        except (TypeError, ValueError):
            continue
        if slat == 0 and slon == 0:
            continue
        try:
            elat, elon = float(t.elat), float(t.elon)
        except (TypeError, ValueError):
            elat = elon = 0.0
        try:
            when = dt.datetime.strptime(f"{t.date} {t.time}", "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            when = dt.datetime(yr, 1, 1)
        t_hours = round((when - dt.datetime(yr, 1, 1)).total_seconds() / 3600.0, 1)
        num = lambda v, f=int: (f(v) if v not in (None, "", "nan") else None)  # noqa: E731
        rows.append({
            "id": f"{yr}-{t.om}", "yr": yr, "date": when, "mag": num(t.mag),
            "st": t.st, "fat": num(t.fat) or 0, "inj": num(t.inj) or 0,
            "len_mi": num(t.len, float), "wid_yd": num(t.wid),
            "slat": slat, "slon": slon, "elat": elat, "elon": elon, "t_hours": t_hours,
        })
    out = pd.DataFrame(rows)
    print(f"  parsed {len(out):,} tornadoes, {out['yr'].min()}–{out['yr'].max()}")

    engine = create_engine(DATABASE_URL)
    out.to_sql("tornadoes", engine, if_exists="replace", index=False, dtype={
        "id": Text(), "yr": Integer(), "date": TIMESTAMP(), "mag": Integer(), "st": Text(),
        "fat": Integer(), "inj": Integer(), "len_mi": Float(), "wid_yd": Integer(),
        "slat": Float(), "slon": Float(), "elat": Float(), "elon": Float(), "t_hours": Float()})
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE tornadoes ADD COLUMN geom geometry(Geometry, 4326)"))
        conn.execute(text("""
            UPDATE tornadoes SET geom = CASE WHEN elat <> 0 OR elon <> 0
              THEN ST_SetSRID(ST_MakeLine(ST_MakePoint(slon, slat), ST_MakePoint(elon, elat)), 4326)
              ELSE ST_SetSRID(ST_MakePoint(slon, slat), 4326) END"""))
        conn.execute(text("CREATE INDEX tornadoes_geom_idx ON tornadoes USING GIST (geom)"))
        conn.execute(text("CREATE INDEX tornadoes_yr_idx ON tornadoes (yr)"))
    print(f"-> loaded 'tornadoes' ({len(out):,} rows)")


if __name__ == "__main__":
    main()
