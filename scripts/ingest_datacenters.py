"""
Data-center ingestion — existing US data centers from OpenStreetMap (Overpass).

Pulls facilities tagged telecom/man_made/building = data_center, keeps their
name/operator/point, spatially assigns each to its county (PostGIS ST_Contains),
and loads two tables:
  data_centers  — one row per facility (for the map overlay + "list in region")
  dc_counts     — count per county and per state (for the "Color by" metric)

Coverage note: OSM is a partial, crowd-sourced view of *existing* facilities
(~1.5k), not an exhaustive registry, and excludes planned/under-construction.

Usage:
    uv run python scripts/ingest_datacenters.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import os
import pathlib

import pandas as pd
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.types import BigInteger, Float, Text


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

OVERPASS = "https://overpass-api.de/api/interpreter"
UA = {"User-Agent": "almanac/1.0 (US data-center map)"}
QUERY = """
[out:json][timeout:180];
area["ISO3166-1"="US"][admin_level=2]->.us;
(
  nwr["telecom"="data_center"](area.us);
  nwr["man_made"="data_center"](area.us);
  nwr["building"="data_center"](area.us);
);
out tags center;
"""


def fetch_osm() -> list[dict]:
    r = requests.post(OVERPASS, data=QUERY.encode(), headers=UA, timeout=240)
    r.raise_for_status()
    out = []
    for e in r.json()["elements"]:
        t = e.get("tags", {})
        c = e.get("center") or {"lat": e.get("lat"), "lon": e.get("lon")}
        if c.get("lat") is None or c.get("lon") is None:
            continue
        out.append({
            "osm_id": f"{e['type'][0]}{e['id']}",
            "name": t.get("name"),
            "operator": t.get("operator"),
            "lat": float(c["lat"]),
            "lon": float(c["lon"]),
        })
    print(f"  OSM: {len(out)} data-center facilities")
    return out


def main():
    engine = create_engine(DATABASE_URL)
    facilities = fetch_osm()
    df = pd.DataFrame(facilities)

    # Assign each facility to a county via a spatial join in PostGIS. Load the
    # points into a temp table, join against counties.geom, read back the geoids.
    df[["osm_id", "name", "operator", "lat", "lon"]].to_sql(
        "_dc_tmp", engine, if_exists="replace", index=False,
        dtype={"osm_id": Text(), "name": Text(), "operator": Text(),
               "lat": Float(), "lon": Float()})
    join_sql = """
      SELECT t.osm_id, t.name, t.operator, t.lat, t.lon,
             c.geoid AS county_geoid, left(c.geoid, 2) AS state_geoid
      FROM _dc_tmp t
      LEFT JOIN counties c
        ON ST_Contains(c.geom, ST_SetSRID(ST_Point(t.lon, t.lat), 4326))
    """
    with engine.connect() as conn:
        joined = pd.read_sql(text(join_sql), conn)
        conn.execute(text("DROP TABLE IF EXISTS _dc_tmp"))
        conn.commit()

    inside = joined["county_geoid"].notna().sum()
    print(f"  spatial join: {inside}/{len(joined)} facilities matched a US county")

    joined.to_sql("data_centers", engine, if_exists="replace", index=False,
                  dtype={"osm_id": Text(), "name": Text(), "operator": Text(),
                         "lat": Float(), "lon": Float(),
                         "county_geoid": Text(), "state_geoid": Text()})

    # Counts per county + per state (only matched facilities).
    matched = joined.dropna(subset=["county_geoid"])
    county = matched.groupby("county_geoid").size().rename("dc_count")
    state = matched.groupby("state_geoid").size().rename("dc_count")
    rows = ([{"level": "county", "geoid": g, "dc_count": int(n)} for g, n in county.items()]
            + [{"level": "state", "geoid": g, "dc_count": int(n)} for g, n in state.items()])
    counts = pd.DataFrame(rows)
    counts.to_sql("dc_counts", engine, if_exists="replace", index=False,
                  dtype={"level": Text(), "geoid": Text(), "dc_count": BigInteger()})

    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX data_centers_county_idx ON data_centers (county_geoid)"))
        conn.execute(text("CREATE INDEX dc_counts_geoid_idx ON dc_counts (geoid)"))
        conn.commit()
    print(f"-> loaded 'data_centers' ({len(joined)}) and 'dc_counts' "
          f"({len(county)} counties, {len(state)} states)")


if __name__ == "__main__":
    main()
