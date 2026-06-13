"""
Commuting-flow ingestion — county-to-county worker flows from the Census Bureau's
2016–2020 ACS Commuting Flows (Table 1: residence county → workplace county,
"Workers 16+ in the labor force who worked outside the home").

Builds `commute_flows` (res_geoid, wp_geoid, workers) at the 5-digit county level.
Workplace state is coded 3-digit (US = '0' + 2-digit state FIPS; foreign codes
sit outside 1–56 and are dropped). The map turns a county's rows into ArcLayer
flows; endpoints come from county centroids at query time.

Usage:
    uv run python scripts/ingest_commutes.py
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

URL = ("https://www2.census.gov/programs-surveys/demo/tables/metro-micro/2020/"
       "commuting-flows-2020/table1.xlsx")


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
    # Header is on the 8th row (0-indexed 7); columns are by position.
    df = pd.read_excel(io.BytesIO(r.content), header=7, dtype=str)
    df = df.iloc[:, :9]
    df.columns = ["res_st", "res_co", "res_sn", "res_cn",
                  "wp_st", "wp_co", "wp_sn", "wp_cn", "workers"]

    def row(rec):
        try:
            wps = int(rec.wp_st)
        except (TypeError, ValueError):
            return None
        if not (1 <= wps <= 56):          # drop foreign workplaces
            return None
        if rec.res_co == "000" or rec.wp_co == "000":
            return None
        res = f"{int(rec.res_st):02d}{int(rec.res_co):03d}"
        wp = f"{wps:02d}{int(rec.wp_co):03d}"
        try:
            w = int(str(rec.workers).replace(",", ""))
        except (TypeError, ValueError):
            return None
        return {"res_geoid": res, "wp_geoid": wp, "workers": w}

    rows = [r for r in (row(rec) for rec in df.itertuples(index=False)) if r]
    out = pd.DataFrame(rows)
    print(f"  parsed {len(out):,} US county→county flows "
          f"({out['res_geoid'].nunique()} residence counties)")

    engine = create_engine(DATABASE_URL)
    out.to_sql("commute_flows", engine, if_exists="replace", index=False,
               dtype={"res_geoid": Text(), "wp_geoid": Text(), "workers": BigInteger()})
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX commute_res_idx ON commute_flows (res_geoid)"))
        conn.execute(text("CREATE INDEX commute_wp_idx ON commute_flows (wp_geoid)"))
    print(f"-> loaded 'commute_flows' ({len(out):,} rows)")


if __name__ == "__main__":
    main()
