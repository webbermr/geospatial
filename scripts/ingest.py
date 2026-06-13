"""
Data ingestion for the whole USA (50 states + DC).

Downloads 2020 Census cartographic boundary files (state / county / tract) and
2020 Decennial P.L. 94-171 P1 total-population counts, joins population onto
each geometry by GEOID, and loads three tables into PostGIS: states, counties,
tracts. Each table has: geoid, name, pop (int), geom (4326).

Tract boundaries and tract population are only available per-state, so those
are fetched in a loop over every state. States/counties come from single
national files.

Idempotent: tables are replaced on each run.

Usage:
    uv run python scripts/ingest.py
Env:
    DATABASE_URL      default postgresql+psycopg://geo:geo@localhost:5432/geo
    CENSUS_API_KEY    required (free: https://api.census.gov/data/key_signup.html)
"""

import os
import pathlib
import zipfile

import geopandas as gpd
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from sqlalchemy import create_engine, text

# Shared session with retries/backoff — the Census API and TIGER server
# occasionally drop connections during a long national run.
SESSION = requests.Session()
_retry = Retry(
    total=5, backoff_factor=1.5,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
)
SESSION.mount("https://", HTTPAdapter(max_retries=_retry))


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
CENSUS_API_KEY = os.environ.get("CENSUS_API_KEY")
if not CENSUS_API_KEY:
    raise SystemExit(
        "CENSUS_API_KEY not set. Get a free key at "
        "https://api.census.gov/data/key_signup.html and put it in .env"
    )

# 50 states + DC have FIPS <= 56; territories (PR, etc.) are >= 60 and excluded.
MAX_STATE_FIPS = 56

RAW = pathlib.Path(__file__).resolve().parent.parent / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

CB = "https://www2.census.gov/geo/tiger/GENZ2020/shp"
DEC = "https://api.census.gov/data/2020/dec/pl"             # P1_001N = total population
LATEST_YEAR = 2023               # current ACS 5-year vintage (the map's default)
HIST_YEARS = [2013, 2018, 2023]  # non-overlapping ACS 5-year endpoints for trends


def acs_url(year: int) -> str:
    return f"https://api.census.gov/data/{year}/acs/acs5"


def subj_url(year: int) -> str:
    return f"https://api.census.gov/data/{year}/acs/acs5/subject"

# ACS detail-table variables (medians + numerator/denominator pairs for rates).
ACS_VARS = [
    "B19013_001E",  # median household income
    "B01002_001E",  # median age
    "B01003_001E",  # total population (ACS estimate)
    "B15003_001E", "B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E",  # education (%BA)
    "B25077_001E",  # median home value (owner-occupied)
    "B17001_001E", "B17001_002E",  # poverty: universe, below poverty
    "B25003_001E", "B25003_002E",  # tenure: occupied units, owner-occupied
    "B25064_001E",  # median gross rent
    "B23025_003E", "B23025_005E",  # employment: civilian labor force, unemployed
    "B05002_001E", "B05002_013E",  # nativity: total, foreign-born
    # ---- Tier 1 additions -------------------------------------------------
    "B08301_001E", "B08301_021E",  # commute: workers total, worked from home
    "B08013_001E", "B08303_001E",  # commute: aggregate travel time, workers w/ commute
    "B25070_001E", "B25070_007E", "B25070_008E", "B25070_009E",  # rent burden buckets
    "B25070_010E", "B25070_011E",  # rent burden: 50%+, not computed
    "B28002_001E", "B28002_004E",  # internet: households, broadband of any type
    "B03002_001E", "B03002_003E", "B03002_004E",  # race/eth: total, NH white, NH black
    "B03002_006E", "B03002_012E",  # race/eth: NH asian, Hispanic/Latino
    "B19083_001E",  # Gini index of income inequality
]
SUBJ_VARS = ["S2701_C05_001E"]  # percent uninsured (no health coverage)

# Non-geometry column types so NULLs and numerics land correctly in PostGIS.
from sqlalchemy.types import BigInteger, Float, Text  # noqa: E402

COL_TYPES = {
    "geoid": Text(), "name": Text(), "pop": BigInteger(), "pop_acs": BigInteger(),
    "income": BigInteger(), "median_age": Float(), "pct_bachelors": Float(),
    "home_value": BigInteger(), "rent": BigInteger(), "poverty_rate": Float(),
    "homeownership": Float(), "unemployment": Float(), "pct_foreign_born": Float(),
    "uninsured_rate": Float(), "density": Float(),
    # ---- Tier 1 additions (all floats) ----
    "mean_commute": Float(), "pct_work_from_home": Float(), "rent_burden": Float(),
    "pct_broadband": Float(), "pct_hispanic": Float(), "pct_white": Float(),
    "pct_black": Float(), "pct_asian": Float(), "gini": Float(),
}
INT_COLS = {"income", "pop_acs", "home_value", "rent"}
# ACS metric columns sourced from the API dicts (density is computed separately).
ACS_COLS = ["income", "median_age", "pop_acs", "pct_bachelors", "home_value",
            "poverty_rate", "homeownership", "rent", "unemployment",
            "pct_foreign_born", "uninsured_rate",
            "mean_commute", "pct_work_from_home", "rent_burden", "pct_broadband",
            "pct_hispanic", "pct_white", "pct_black", "pct_asian", "gini"]


def download(url: str) -> pathlib.Path:
    dest = RAW / url.rsplit("/", 1)[1]
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    r = SESSION.get(url, timeout=300)
    r.raise_for_status()
    dest.write_bytes(r.content)
    return dest


def read_shp_zip(url: str) -> gpd.GeoDataFrame:
    zpath = download(url)
    outdir = RAW / zpath.stem
    if not outdir.exists():
        with zipfile.ZipFile(zpath) as z:
            z.extractall(outdir)
    return gpd.read_file(next(outdir.glob("*.shp"))).to_crs(4326)


def is_state(fips: str) -> bool:
    return fips.isdigit() and int(fips) <= MAX_STATE_FIPS


def census_get(base: str, params: dict) -> list[list[str]]:
    params = {**params, "key": CENSUS_API_KEY}
    r = SESSION.get(base, params=params, timeout=120)
    r.raise_for_status()
    return r.json()


def geoid_of(row: list[str], idx: dict[str, int]) -> str:
    parts = [row[idx["state"]]]
    if "county" in idx:
        parts.append(row[idx["county"]])
    if "tract" in idx:
        parts.append(row[idx["tract"]])
    if "place" in idx:                 # place geoid = state(2) + place(5)
        parts.append(row[idx["place"]])
    return "".join(parts)


def pop_from_rows(rows: list[list[str]]) -> dict[str, int]:
    header, *data = rows
    idx = {c: i for i, c in enumerate(header)}
    return {geoid_of(row, idx): int(row[idx["P1_001N"]]) for row in data}


def _num(v):
    """ACS uses large negative codes (e.g. -666666666) for N/A -> None."""
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x < 0 else x


def _rate(num, den):
    """Percentage num/den, or None if the denominator is missing/zero."""
    return (100.0 * num / den) if (num is not None and den) else None


def _ratio(num, den):
    """Plain num/den (not a percentage), or None if denominator missing/zero."""
    return (num / den) if (num is not None and den) else None


def acs_from_rows(rows: list[list[str]]) -> dict[str, dict]:
    header, *data = rows
    idx = {c: i for i, c in enumerate(header)}
    out = {}
    for row in data:
        # Safe getter: returns None for variables not in this vintage's response
        # (e.g. B28002 broadband doesn't exist in the 2009-2013 ACS).
        g = lambda v: _num(row[idx[v]]) if v in idx else None  # noqa: E731
        total25 = g("B15003_001E")
        bach = sum(g(v) or 0 for v in ("B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E"))
        income, home, rent = g("B19013_001E"), g("B25077_001E"), g("B25064_001E")
        pop_acs = g("B01003_001E")
        # Rent burden: renters paying 30%+ of income, over those it's computed for.
        rb_num = sum(g(v) or 0 for v in
                     ("B25070_007E", "B25070_008E", "B25070_009E", "B25070_010E"))
        rb_total, rb_nc = g("B25070_001E"), g("B25070_011E")
        rb_den = (rb_total - (rb_nc or 0)) if rb_total is not None else None
        race_total = g("B03002_001E")
        out[geoid_of(row, idx)] = {
            # region name, present only when NAME was requested (history rows)
            "name": row[idx["NAME"]] if "NAME" in idx else None,
            "income": None if income is None else int(income),
            "median_age": g("B01002_001E"),
            "pop_acs": None if pop_acs is None else int(pop_acs),
            "pct_bachelors": _rate(bach, total25),
            "home_value": None if home is None else int(home),
            "rent": None if rent is None else int(rent),
            "poverty_rate": _rate(g("B17001_002E"), g("B17001_001E")),
            "homeownership": _rate(g("B25003_002E"), g("B25003_001E")),
            "unemployment": _rate(g("B23025_005E"), g("B23025_003E")),
            "pct_foreign_born": _rate(g("B05002_013E"), g("B05002_001E")),
            "uninsured_rate": None,  # filled from the subject table
            # ---- Tier 1 additions ----
            "mean_commute": _ratio(g("B08013_001E"), g("B08303_001E")),
            "pct_work_from_home": _rate(g("B08301_021E"), g("B08301_001E")),
            "rent_burden": _rate(rb_num, rb_den),
            "pct_broadband": _rate(g("B28002_004E"), g("B28002_001E")),
            "pct_hispanic": _rate(g("B03002_012E"), race_total),
            "pct_white": _rate(g("B03002_003E"), race_total),
            "pct_black": _rate(g("B03002_004E"), race_total),
            "pct_asian": _rate(g("B03002_006E"), race_total),
            "gini": g("B19083_001E"),
        }
    return out


def subj_uninsured(rows: list[list[str]]) -> dict[str, float]:
    """{geoid: percent uninsured} from subject table S2701."""
    header, *data = rows
    idx = {c: i for i, c in enumerate(header)}
    return {geoid_of(row, idx): _num(row[idx["S2701_C05_001E"]]) for row in data}


SQMI = 2589988.110336  # square meters per square mile


def fetch_acs(scope: dict, year: int = LATEST_YEAR, with_name: bool = False) -> dict[str, dict]:
    """Detail-table metrics merged with the subject-table uninsured rate, for a
    given ACS 5-year vintage. Broadband (B28002) only exists from 2015 on, so it
    is dropped (-> None) for older years; a missing subject table leaves
    uninsured null rather than erroring."""
    vars_ = [v for v in ACS_VARS if not (year < 2015 and v.startswith("B28002"))]
    get = ("NAME," if with_name else "") + ",".join(vars_)
    acs = acs_from_rows(census_get(acs_url(year), {"get": get, **scope}))
    try:
        for gid, v in subj_uninsured(
                census_get(subj_url(year), {"get": ",".join(SUBJ_VARS), **scope})).items():
            if gid in acs:
                acs[gid]["uninsured_rate"] = v
    except requests.HTTPError:
        pass  # subject table absent for this vintage -> uninsured stays null
    return acs


def finalize(gdf, pop, acs, level) -> gpd.GeoDataFrame:
    gdf = gdf.copy()
    gdf["geoid"] = gdf["GEOID"]
    gdf["name"] = gdf["NAME"]
    gdf["pop"] = gdf["geoid"].map(pop).fillna(0).astype(int)

    def conv(x, c):                          # keep ints as ints; NaN/None -> SQL NULL
        if x is None or (isinstance(x, float) and pd.isna(x)):
            return None
        return int(x) if c in INT_COLS else float(x)

    for col in ACS_COLS:
        raw = gdf["geoid"].map(lambda g, c=col: (acs.get(g) or {}).get(c))
        # dtype=object stops pandas re-floatifying ints when None is present.
        gdf[col] = pd.Series([conv(x, col) for x in raw], index=gdf.index, dtype=object)

    # Population density (residents / sq mile) from the boundary file's land area.
    aland = pd.to_numeric(gdf["ALAND"], errors="coerce")
    gdf["density"] = pd.Series(
        [float(p) / (a / SQMI) if (a and a > 0) else None for p, a in zip(gdf["pop"], aland)],
        index=gdf.index, dtype=object)

    cols = ["geoid", "name", "pop", "density"] + ACS_COLS + ["geometry"]
    out = gdf[cols].rename_geometry("geom")
    miss = sum(1 for v in out["income"] if v is None)
    print(f"  {level}: {len(out)} features, {miss} missing income")
    return out


def build_states() -> gpd.GeoDataFrame:
    gdf = read_shp_zip(f"{CB}/cb_2020_us_state_500k.zip")
    gdf = gdf[gdf["STATEFP"].map(is_state)]
    pop = pop_from_rows(census_get(DEC, {"get": "P1_001N", "for": "state:*"}))
    return finalize(gdf, pop, fetch_acs({"for": "state:*"}), "state")


def build_counties() -> gpd.GeoDataFrame:
    gdf = read_shp_zip(f"{CB}/cb_2020_us_county_500k.zip")
    gdf = gdf[gdf["STATEFP"].map(is_state)]
    pop = pop_from_rows(census_get(DEC, {"get": "P1_001N", "for": "county:*", "in": "state:*"}))
    return finalize(gdf, pop, fetch_acs({"for": "county:*", "in": "state:*"}), "county")


def build_places() -> gpd.GeoDataFrame:
    """Incorporated places + census-designated places (cities/towns). geoid is
    7-digit state+place; loaded nationally, served per-state by the API."""
    gdf = read_shp_zip(f"{CB}/cb_2020_us_place_500k.zip")
    gdf = gdf[gdf["STATEFP"].map(is_state)]
    scope = {"for": "place:*", "in": "state:*"}
    pop = pop_from_rows(census_get(DEC, {"get": "P1_001N", **scope}))
    return finalize(gdf, pop, fetch_acs(scope), "place")


def build_tracts(state_fips: list[str]) -> gpd.GeoDataFrame:
    parts, pop, acs = [], {}, {}
    for i, fips in enumerate(state_fips, 1):
        print(f"  tracts {i}/{len(state_fips)} state {fips}", end="\r")
        parts.append(read_shp_zip(f"{CB}/cb_2020_{fips}_tract_500k.zip"))
        pop.update(pop_from_rows(census_get(
            DEC, {"get": "P1_001N", "for": "tract:*", "in": f"state:{fips} county:*"})))
        acs.update(fetch_acs({"for": "tract:*", "in": f"state:{fips} county:*"}))
    print()
    gdf = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=4326)
    return finalize(gdf, pop, acs, "tract")


def load_geo(engine, table: str, layer: gpd.GeoDataFrame):
    """Replace a PostGIS table from a GeoDataFrame and (re)build its indexes."""
    layer.to_postgis(table, engine, if_exists="replace", index=False, dtype=COL_TYPES)
    with engine.connect() as conn:
        conn.execute(text(f"CREATE INDEX {table}_geom_idx ON {table} USING GIST (geom)"))
        conn.execute(text(f"CREATE INDEX {table}_geoid_idx ON {table} (geoid)"))
        conn.commit()
    print(f"  -> loaded '{table}' ({len(layer)} rows)")


def build_history(engine):
    """Long table of ACS metrics across vintages (2013/2018/2023) at state &
    county level — the time dimension. No geometry; the map joins it to current
    boundaries by geoid. Tracts are excluded (2020 boundary change)."""
    scopes = {"state": {"for": "state:*"},
              "county": {"for": "county:*", "in": "state:*"}}
    rows = []
    for year in HIST_YEARS:
        for level, scope in scopes.items():
            acs = fetch_acs(scope, year=year, with_name=True)
            kept = 0
            for geoid, m in acs.items():
                if not is_state(geoid[:2]):       # drop PR/territories
                    continue
                rec = {"level": level, "geoid": geoid, "name": m.get("name"), "year": year}
                rec.update({c: m.get(c) for c in ACS_COLS})
                rows.append(rec)
                kept += 1
            print(f"  history {year} {level}: {kept} rows")
    df = pd.DataFrame(rows)
    for c in ACS_COLS:                            # numeric cols -> float, None -> NULL
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["year"] = df["year"].astype(int)
    df.to_sql("metrics_history", engine, if_exists="replace", index=False,
              dtype={"level": Text(), "geoid": Text(), "name": Text(), "year": BigInteger()})
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX metrics_history_ly_idx ON metrics_history (level, year)"))
        conn.execute(text("CREATE INDEX metrics_history_geoid_idx ON metrics_history (geoid)"))
        conn.commit()
    print(f"  -> loaded 'metrics_history' ({len(df)} rows)")


def main():
    engine = create_engine(DATABASE_URL)
    with engine.connect() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        conn.commit()

    print("[states]")
    states = build_states()
    state_fips = sorted(states["geoid"].tolist())

    print("[counties]")
    counties = build_counties()

    print("[places]")
    places = build_places()

    print("[tracts]")
    tracts = build_tracts(state_fips)

    load_geo(engine, "states", states)
    load_geo(engine, "counties", counties)
    load_geo(engine, "places", places)
    load_geo(engine, "tracts", tracts)

    print("[history]")
    build_history(engine)

    print("done.")


if __name__ == "__main__":
    main()
