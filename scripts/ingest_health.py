"""
Health-data ingestion — CDC PLACES (Local Data for Better Health, 2024 release).

Model-based small-area estimates of chronic-disease, prevention, risk-behavior,
disability, and health-status measures. Published at county / place / census
tract (locationid = the same FIPS geoids this project already uses), so it joins
straight onto the census geographies. We pull a curated 12 measures at "Crude
prevalence" (the value type common to all three levels) and pivot them into one
wide `health` table keyed by geoid.

This is a SEPARATE source from scripts/ingest.py and loads only the `health`
table; the census tables are untouched.

Usage:
    uv run python scripts/ingest_health.py
Env:
    DATABASE_URL    default postgresql+psycopg://geo:geo@localhost:5432/geo
    CDC_APP_TOKEN   optional Socrata app token (higher rate limits; not required)
"""

import os
import pathlib

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from sqlalchemy import create_engine, text
from sqlalchemy.types import Float, Text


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
APP_TOKEN = os.environ.get("CDC_APP_TOKEN")

# Curated measures: db_key -> (MeasureId, label). Crude prevalence, unit %.
MEASURES = {
    "obesity":          ("OBESITY", "Obesity"),
    "diabetes":         ("DIABETES", "Diabetes"),
    "bphigh":           ("BPHIGH", "High blood pressure"),
    "smoking":          ("CSMOKING", "Current smoking"),
    "no_activity":      ("LPA", "No leisure-time physical activity"),
    "mental_distress":  ("MHLTH", "Frequent mental distress"),
    "poor_health":      ("GHLTH", "Fair/poor self-rated health"),
    "asthma":           ("CASTHMA", "Current asthma"),
    "copd":             ("COPD", "COPD"),
    "uninsured_adults": ("ACCESS2", "No health insurance (adults 18-64)"),
    "checkup":          ("CHECKUP", "Routine checkup in past year"),
    "disability":       ("DISABILITY", "Any disability"),
}
MID_TO_KEY = {mid: key for key, (mid, _) in MEASURES.items()}

# Socrata dataset ids (data.cdc.gov), one per geography level. Use the 2024
# release: it has complete national coverage of our 12 measures, whereas the
# 2025 release published only a partial measure set for some states (e.g. KY, PA
# have only ~5 unrelated measures), leaving them blank.
DATASETS = {
    "county": "fu4u-a9bh",
    "place":  "sd8v-uq83",
    "tract":  "ai6z-tcin",
}

SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(max_retries=Retry(
    total=5, backoff_factor=1.5, status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"])))


def fetch_level(level: str, dataset: str) -> dict[str, dict]:
    """Page the dataset for our 12 measures at crude prevalence, returning
    {geoid: {name, <measure_key>: value, ...}}."""
    base = f"https://data.cdc.gov/resource/{dataset}.json"
    headers = {"X-App-Token": APP_TOKEN} if APP_TOKEN else {}
    ids = ",".join(f"'{mid}'" for mid, _ in MEASURES.values())
    where = f"data_value_type='Crude prevalence' AND measureid in ({ids})"
    out: dict[str, dict] = {}
    offset, page = 0, 50000
    while True:
        rows = SESSION.get(base, params={
            "$select": "locationid,locationname,measureid,data_value",
            "$where": where, "$limit": page, "$offset": offset,
            "$order": ":id",   # stable order — required for correct offset paging
        }, headers=headers, timeout=120).json()
        if not rows:
            break
        for r in rows:
            gid = r.get("locationid")
            val = r.get("data_value")
            key = MID_TO_KEY.get(r.get("measureid"))
            if not gid or key is None:
                continue
            rec = out.setdefault(gid, {"name": r.get("locationname")})
            rec[key] = float(val) if val not in (None, "") else None
        offset += page
        print(f"  {level}: {len(out)} geoids ({offset} rows scanned)", end="\r")
    print(f"  {level}: {len(out)} geoids" + " " * 20)
    return out


def add_state_estimates(engine):
    """CDC PLACES has no state-level data. Synthesize a state row per measure as
    the population-weighted average of that state's *tracts* (weight = tract 2020
    population). Tracts give the most complete coverage (some states lack county
    crude estimates) and use 2020 geoids matching ours. Labeled as derived in the
    UI/chat. Idempotent. (CT tracts were renumbered in 2022 and won't join.)"""
    cols = list(MEASURES)
    wavg = ", ".join(
        f"sum(h.{m} * c.pop)::float / "
        f"nullif(sum(CASE WHEN h.{m} IS NOT NULL THEN c.pop END), 0) AS {m}"
        for m in cols)
    sql = f"""
      DELETE FROM health WHERE level = 'state';
      INSERT INTO health (level, geoid, name, {", ".join(cols)})
      SELECT 'state', s.geoid, s.name, {", ".join('sub.' + m for m in cols)}
      FROM (
        SELECT left(h.geoid, 2) AS st, {wavg}
        FROM health h JOIN tracts c ON c.geoid = h.geoid
        WHERE h.level = 'tract'
        GROUP BY left(h.geoid, 2)
      ) sub
      JOIN states s ON s.geoid = sub.st;
    """
    with engine.begin() as conn:
        conn.execute(text(sql))
    print("  -> added population-weighted state estimates (from tracts)")


def main():
    engine = create_engine(DATABASE_URL)
    frames = []
    for level, dataset in DATASETS.items():
        data = fetch_level(level, dataset)
        for gid, rec in data.items():
            row = {"level": level, "geoid": gid, "name": rec.get("name")}
            for key in MEASURES:
                row[key] = rec.get(key)
            frames.append(row)

    df = pd.DataFrame(frames)
    for key in MEASURES:
        df[key] = pd.to_numeric(df[key], errors="coerce")
    dtype = {"level": Text(), "geoid": Text(), "name": Text(),
             **{k: Float() for k in MEASURES}}
    df.to_sql("health", engine, if_exists="replace", index=False, dtype=dtype)
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX health_geoid_idx ON health (geoid)"))
        conn.execute(text("CREATE INDEX health_level_idx ON health (level)"))
        conn.commit()
    counts = df["level"].value_counts().to_dict()
    print(f"-> loaded 'health' ({len(df)} rows: "
          f"{', '.join(f'{lv} {counts.get(lv, 0)}' for lv in DATASETS)})")
    add_state_estimates(engine)


if __name__ == "__main__":
    main()
