"""
Migration-flow ingestion — IRS SOI county-to-county migration (2021→2022, the
latest release). The "county inflow" file lists, for each destination county, the
origin counties its new residents came from, with n1 = number of tax returns
(≈ households). Those are directed origin→destination edges, so this one file
serves both "where movers came from" (inbound) and "where movers went" (outbound).

Builds `migration_flows` (orig_geoid, dest_geoid, households), 5-digit county
geoids, dropping IRS aggregate rows (state-fips 96–98) and same-county rows.

Usage:
    uv run python scripts/ingest_migration.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import io
import os
import pathlib

import pandas as pd
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.types import BigInteger, Text

URL = "https://www.irs.gov/pub/irs-soi/countyinflow2122.csv"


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
            y2s, y2c = int(t.y2_statefips), int(t.y2_countyfips)
            y1s, y1c = int(t.y1_statefips), int(t.y1_countyfips)
            n = int(t.n1)
        except (TypeError, ValueError):
            continue
        # Real county→county only: drop IRS aggregates (state 96/97/98, county 0
        # or the 90xx pseudo-counties) and non-positive / suppressed counts.
        if y1s > 56 or y2s > 56 or y1c in (0,) or y2c in (0,) or y1c >= 900 or y2c >= 900 or n <= 0:
            continue
        orig, dest = f"{y1s:02d}{y1c:03d}", f"{y2s:02d}{y2c:03d}"
        if orig == dest:
            continue
        rows.append({"orig_geoid": orig, "dest_geoid": dest, "households": n})
    out = pd.DataFrame(rows)
    print(f"  parsed {len(out):,} county→county migration edges "
          f"({out['dest_geoid'].nunique()} destination counties)")

    engine = create_engine(DATABASE_URL)
    out.to_sql("migration_flows", engine, if_exists="replace", index=False,
               dtype={"orig_geoid": Text(), "dest_geoid": Text(), "households": BigInteger()})
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX migration_orig_idx ON migration_flows (orig_geoid)"))
        conn.execute(text("CREATE INDEX migration_dest_idx ON migration_flows (dest_geoid)"))
    print(f"-> loaded 'migration_flows' ({len(out):,} rows)")


if __name__ == "__main__":
    main()
