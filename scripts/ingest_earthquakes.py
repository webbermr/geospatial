"""
Earthquake ingestion — USGS earthquake catalog (FDSN event service) for the US
region. Pulls magnitude-4.5-and-greater quakes since 2000 across a bounding box
covering the lower 48, Alaska, Hawaii and Puerto Rico, as GeoJSON.

Builds `earthquakes` (id, time, mag, depth_km, place, lon, lat, geom point), with
a GiST index on geom for "quakes near <region>" spatial queries.

Usage:
    uv run python scripts/ingest_earthquakes.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import datetime as dt
import os
import pathlib

import pandas as pd
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.types import BigInteger, Float, Text, TIMESTAMP

QUERY = "https://earthquake.usgs.gov/fdsnws/event/1/query"
PARAMS = {
    "format": "geojson", "starttime": "2000-01-01", "minmagnitude": 4.5,
    "minlatitude": 18, "maxlatitude": 72, "minlongitude": -180, "maxlongitude": -65,
    "orderby": "time", "limit": 20000,
}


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
    r = requests.get(QUERY, params=PARAMS, headers={"User-Agent": "almanac/1.0"}, timeout=120)
    r.raise_for_status()
    feats = r.json()["features"]
    rows = []
    for f in feats:
        p, g = f["properties"], f["geometry"]
        if not g or not g.get("coordinates") or p.get("mag") is None:
            continue
        lon, lat, depth = (g["coordinates"] + [None, None, None])[:3]
        rows.append({
            "id": f["id"], "time": dt.datetime.utcfromtimestamp(p["time"] / 1000),
            "mag": float(p["mag"]), "depth_km": depth, "place": p.get("place"),
            "lon": lon, "lat": lat,
        })
    df = pd.DataFrame(rows)
    print(f"  parsed {len(df):,} quakes, M{df['mag'].min():.1f}–{df['mag'].max():.1f}, "
          f"{df['time'].min().date()}–{df['time'].max().date()}")

    engine = create_engine(DATABASE_URL)
    df.to_sql("earthquakes", engine, if_exists="replace", index=False,
              dtype={"id": Text(), "time": TIMESTAMP(), "mag": Float(),
                     "depth_km": Float(), "place": Text(), "lon": Float(), "lat": Float()})
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE earthquakes ADD COLUMN geom geometry(Point, 4326)"))
        conn.execute(text("UPDATE earthquakes SET geom = ST_SetSRID(ST_MakePoint(lon, lat), 4326)"))
        conn.execute(text("CREATE INDEX earthquakes_geom_idx ON earthquakes USING GIST (geom)"))
        conn.execute(text("CREATE INDEX earthquakes_mag_idx ON earthquakes (mag)"))
    print(f"-> loaded 'earthquakes' ({len(df):,} rows)")


if __name__ == "__main__":
    main()
