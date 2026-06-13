"""
Election ingestion — county-level US presidential results for the last four
elections (2012, 2016, 2020, 2024), from the tonmcg GitHub dataset (ungated;
already aggregated to two-party county totals keyed by 5-digit county FIPS = our
county geoid). State totals are summed from counties.

Builds an `elections` table (level, geoid, name, year, votes_dem, votes_gop,
total_votes, pct_dem, pct_gop, margin, winner), where margin = pct_dem − pct_gop
in percentage points (positive = Democratic, negative = Republican).

Usage:
    uv run python scripts/ingest_elections.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import io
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

RAW = "https://raw.githubusercontent.com/tonmcg/US_County_Level_Election_Results_08-24/master"
UA = {"User-Agent": "almanac/1.0"}
METRIC_COLS = ["votes_dem", "votes_gop", "total_votes", "pct_dem", "pct_gop", "margin"]


def _get(url) -> pd.DataFrame:
    r = requests.get(url, headers=UA, timeout=90)
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text), dtype=str)


def _norm(geoid) -> str | None:
    """Zero-pad county FIPS to 5 digits; drop blanks (e.g. Alaska districts)."""
    s = "" if geoid is None or (isinstance(geoid, float) and pd.isna(geoid)) else str(geoid).strip()
    if not s.isdigit():
        return None
    return s.zfill(5)


def _f(v):
    """Parse a numeric cell to float, or None for blank/NaN."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(x) else x


def year_rows(year: int) -> list[dict]:
    if year == 2012:
        df = _get(f"{RAW}/US_County_Level_Presidential_Results_12-16.csv")
        get = lambda r, c: r.get(f"{c}_2012")  # noqa: E731
        fips_col = "FIPS"   # 5-digit combined county geoid (county_fips here is 3-digit only)
    else:
        df = _get(f"{RAW}/{year}_US_County_Level_Presidential_Results.csv")
        get = lambda r, c: r.get(c)  # noqa: E731
        # per-year files vary: 2020/2024 use county_fips, 2016 uses combined_fips
        fips_col = "county_fips" if "county_fips" in df.columns else "combined_fips"
    out = []
    for _, r in df.iterrows():
        geoid = _norm(r.get(fips_col))
        dem, gop = _f(get(r, "votes_dem")), _f(get(r, "votes_gop"))
        if geoid is None or dem is None or gop is None:
            continue
        total = _f(get(r, "total_votes")) or (dem + gop)
        if not total:
            continue
        pdem, pgop = 100.0 * dem / total, 100.0 * gop / total
        out.append({
            "level": "county", "geoid": geoid, "name": r.get("county_name"), "year": year,
            "votes_dem": int(dem), "votes_gop": int(gop), "total_votes": int(total),
            "pct_dem": pdem, "pct_gop": pgop, "margin": pdem - pgop,
        })
    print(f"  {year}: {len(out)} counties")
    return out


def main():
    engine = create_engine(DATABASE_URL)
    rows = []
    for year in (2012, 2016, 2020, 2024):
        rows += year_rows(year)
    df = pd.DataFrame(rows)

    # State rows: sum each state's counties per year, recompute pct/margin.
    df["st"] = df["geoid"].str[:2]
    g = df.groupby(["st", "year"], as_index=False).agg(
        votes_dem=("votes_dem", "sum"), votes_gop=("votes_gop", "sum"),
        total_votes=("total_votes", "sum"))
    g["pct_dem"] = 100.0 * g["votes_dem"] / g["total_votes"]
    g["pct_gop"] = 100.0 * g["votes_gop"] / g["total_votes"]
    g["margin"] = g["pct_dem"] - g["pct_gop"]
    # state names from the states table
    names = dict(pd.read_sql("SELECT geoid, name FROM states", engine).values)
    state_rows = [{
        "level": "state", "geoid": r.st, "name": names.get(r.st), "year": int(r.year),
        "votes_dem": int(r.votes_dem), "votes_gop": int(r.votes_gop),
        "total_votes": int(r.total_votes), "pct_dem": r.pct_dem, "pct_gop": r.pct_gop,
        "margin": r.margin,
    } for r in g.itertuples()]

    full = pd.concat([df.drop(columns="st"), pd.DataFrame(state_rows)], ignore_index=True)
    full["winner"] = full["margin"].map(
        lambda m: None if pd.isna(m) else ("Democratic" if m > 0 else "Republican"))
    for c in METRIC_COLS:
        full[c] = pd.to_numeric(full[c], errors="coerce")

    dtype = {"level": Text(), "geoid": Text(), "name": Text(), "year": BigInteger(),
             "votes_dem": BigInteger(), "votes_gop": BigInteger(), "total_votes": BigInteger(),
             "pct_dem": Float(), "pct_gop": Float(), "margin": Float(), "winner": Text()}
    full.to_sql("elections", engine, if_exists="replace", index=False, dtype=dtype)
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX elections_ly_idx ON elections (level, year)"))
        conn.execute(text("CREATE INDEX elections_geoid_idx ON elections (geoid)"))
        conn.commit()
    print(f"-> loaded 'elections' ({len(full)} rows: "
          f"{len(df)} county + {len(state_rows)} state across 4 years)")


if __name__ == "__main__":
    main()
