"""
Power-plant ingestion — WRI Global Power Plant Database (US subset): every US
generating station with location, primary fuel, and capacity (MW).

Builds `power_plants` (name, fuel, capacity_mw, lat, lon, geom), GiST-indexed,
for the map overlay (points colored by fuel, sized by capacity) and chat.

Usage:
    uv run python scripts/ingest_powerplants.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import io
import os
import pathlib

import pandas as pd
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.types import Float, Text

URL = ("https://raw.githubusercontent.com/wri/global-power-plant-database/master/"
       "output_database/global_power_plant_database.csv")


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
    df = pd.read_csv(io.StringIO(r.text), low_memory=False)
    us = df[df["country"] == "USA"].copy()
    us = us.dropna(subset=["latitude", "longitude"])
    out = pd.DataFrame({
        "name": us["name"], "fuel": us["primary_fuel"],
        "capacity_mw": pd.to_numeric(us["capacity_mw"], errors="coerce"),
        "lat": us["latitude"], "lon": us["longitude"],
    })
    print(f"  {len(out):,} US plants; fuels: {out['fuel'].value_counts().head(6).to_dict()}")

    engine = create_engine(DATABASE_URL)
    out.to_sql("power_plants", engine, if_exists="replace", index=False,
               dtype={"name": Text(), "fuel": Text(), "capacity_mw": Float(),
                      "lat": Float(), "lon": Float()})
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE power_plants ADD COLUMN geom geometry(Point, 4326)"))
        conn.execute(text("UPDATE power_plants SET geom = ST_SetSRID(ST_MakePoint(lon, lat), 4326)"))
        conn.execute(text("CREATE INDEX power_plants_geom_idx ON power_plants USING GIST (geom)"))
    print(f"-> loaded 'power_plants' ({len(out):,} rows)")


if __name__ == "__main__":
    main()
