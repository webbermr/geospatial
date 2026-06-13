"""
Weather/climate ingestion — two sources, one `weather` table.

1. FEMA National Risk Index (county ArcGIS feature service) — natural-hazard risk
   scores (0-100) keyed by STCOFIPS (= our county geoid): riverine & coastal
   flood, hurricane, tornado, heat wave, wildfire, winter weather.
2. Open-Meteo archive (free, no key) — recent climate normals (avg temperature,
   annual precipitation, annual snowfall) computed at each county centroid.

Loads a `weather` table at county level, then adds population-weighted state
rows (like scripts/ingest_health.add_state_estimates). Flood-zone polygons are
NOT ingested — they're queried live from FEMA NFHL (see weather_query.flood_zones
and /api/flood). Census tables are untouched.

Usage:
    uv run python scripts/ingest_weather.py
Env:
    DATABASE_URL  default postgresql+psycopg://geo:geo@localhost:5432/geo
"""

import os
import pathlib
import time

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

# Climate columns (Open-Meteo) and hazard columns (NRI field -> our key).
CLIMATE_COLS = ["temp_avg", "precip_annual", "snow_annual"]
RISK_FIELDS = {
    "riverine_flood_risk": "IFLD_RISKS",   # NRI "Inland Flooding" = riverine
    "coastal_flood_risk":  "CFLD_RISKS",
    "hurricane_risk":      "HRCN_RISKS",
    "tornado_risk":        "TRND_RISKS",
    "heat_wave_risk":      "HWAV_RISKS",
    "wildfire_risk":       "WFIR_RISKS",
    "winter_weather_risk": "WNTW_RISKS",
}
ALL_COLS = CLIMATE_COLS + list(RISK_FIELDS)

CLIMATE_START, CLIMATE_END = "2022-01-01", "2023-12-31"   # recent 2-yr normal
CLIMATE_YEARS = 2
BATCH = 20               # county centroids per Open-Meteo request
THROTTLE = 1.5           # seconds between Open-Meteo calls (free-tier rate limit)

NRI = ("https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/"
       "National_Risk_Index_Counties/FeatureServer/0/query")
UA = {"User-Agent": "Mozilla/5.0 Chrome/124 Safari/537.36"}

SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(max_retries=Retry(
    total=8, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"], respect_retry_after_header=True)))


def fetch_nri(state_fips: list[str]) -> dict[str, dict]:
    """{county geoid: {risk_key: score}} — queried per state (the service rejects
    a bare 1=1 / IS NOT NULL predicate, but LIKE 'NN%' works)."""
    out: dict[str, dict] = {}
    cols = ",".join(RISK_FIELDS.values())
    for fips in state_fips:
        rows = SESSION.get(NRI, params={
            "where": f"STCOFIPS LIKE '{fips}%'", "outFields": f"STCOFIPS,{cols}",
            "returnGeometry": "false", "f": "json",
        }, headers=UA, timeout=120).json().get("features", [])
        for f in rows:
            a = f["attributes"]
            gid = a.get("STCOFIPS")
            if gid:
                out[gid] = {k: a.get(fld) for k, fld in RISK_FIELDS.items()}
        print(f"  NRI {fips}: {len(out)} counties", end="\r")
    print(f"  NRI: {len(out)} counties" + " " * 20)
    return out


def county_centroids(engine) -> list[dict]:
    sql = ("SELECT geoid, name, ST_Y(ST_Centroid(geom)) AS lat, "
           "ST_X(ST_Centroid(geom)) AS lon FROM counties ORDER BY geoid")
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql))]


def _annual(daily: dict) -> dict:
    """Reduce a location's daily series to climate normals."""
    def nums(key):
        return [v for v in daily.get(key, []) if v is not None]
    temps = nums("temperature_2m_mean")
    precip = nums("precipitation_sum")
    snow = nums("snowfall_sum")
    return {
        "temp_avg": round(sum(temps) / len(temps), 1) if temps else None,
        "precip_annual": round(sum(precip) / CLIMATE_YEARS, 1) if precip else None,
        "snow_annual": round(sum(snow) / CLIMATE_YEARS, 1) if snow else None,
    }


def fetch_climate(centroids: list[dict], abort_after: int = 6) -> dict[str, dict]:
    """{geoid: climate normals} via batched, throttled Open-Meteo calls. Uses a
    plain (non-retrying) request so a rate-limited batch fails fast and is
    skipped; after `abort_after` consecutive failures it gives up (Open-Meteo's
    free quota is exhausted) so the run never crawls. Best-effort — skipped
    locations keep null climate."""
    out: dict[str, dict] = {}
    fails = 0
    for i in range(0, len(centroids), BATCH):
        chunk = centroids[i:i + BATCH]
        try:
            r = requests.get("https://archive-api.open-meteo.com/v1/archive", params={
                "latitude": ",".join(f"{c['lat']:.4f}" for c in chunk),
                "longitude": ",".join(f"{c['lon']:.4f}" for c in chunk),
                "start_date": CLIMATE_START, "end_date": CLIMATE_END,
                "daily": "temperature_2m_mean,precipitation_sum,snowfall_sum",
                "temperature_unit": "fahrenheit", "precipitation_unit": "inch",
                "timezone": "auto",
            }, timeout=60)
            r.raise_for_status()
            results = r.json()
            if isinstance(results, dict):     # single-location responses aren't wrapped
                results = [results]
            for c, res in zip(chunk, results):
                out[c["geoid"]] = _annual(res.get("daily", {}))
            fails = 0
        except Exception as e:                # noqa: BLE001
            fails += 1
            print(f"\n  climate batch @{i} failed ({str(e)[:50]}) [{fails}/{abort_after}]")
            if fails >= abort_after:
                print(f"  climate: giving up (rate limited) with {len(out)} done")
                break
        print(f"  climate: {len(out)}/{len(centroids)}", end="\r")
        time.sleep(THROTTLE)
    print(f"  climate: {len(out)} locations" + " " * 20)
    return out


def state_centroids(engine) -> list[dict]:
    sql = ("SELECT geoid, name, ST_Y(ST_Centroid(geom)) AS lat, "
           "ST_X(ST_Centroid(geom)) AS lon FROM states ORDER BY geoid")
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql))]


def add_state_estimates(engine):
    """Population-weighted state rows from county weather (weight = county pop).
    Idempotent. (CT counties were renumbered in 2022 and won't join.)"""
    wavg = ", ".join(
        f"sum(w.{c} * t.pop)::float / "
        f"nullif(sum(CASE WHEN w.{c} IS NOT NULL THEN t.pop END), 0) AS {c}"
        for c in ALL_COLS)
    sql = f"""
      DELETE FROM weather WHERE level = 'state';
      INSERT INTO weather (level, geoid, name, {", ".join(ALL_COLS)})
      SELECT 'state', s.geoid, s.name, {", ".join('sub.' + c for c in ALL_COLS)}
      FROM (
        SELECT left(w.geoid, 2) AS st, {wavg}
        FROM weather w JOIN counties t ON t.geoid = w.geoid
        WHERE w.level = 'county'
        GROUP BY left(w.geoid, 2)
      ) sub JOIN states s ON s.geoid = sub.st;
    """
    with engine.begin() as conn:
        conn.execute(text(sql))
    print("  -> added population-weighted state estimates")


def main():
    engine = create_engine(DATABASE_URL)
    centroids = county_centroids(engine)
    state_fips = sorted({c["geoid"][:2] for c in centroids})

    # 1. NRI hazard risk — fast & reliable (the headline weather data).
    print(f"[NRI] {len(state_fips)} states")
    nri = fetch_nri(state_fips)

    # 2. State climate first (51 centroids, cheap) so it's secured before any
    #    county-climate calls burn the Open-Meteo quota.
    print("[climate: states] Open-Meteo")
    sclimate = fetch_climate(state_centroids(engine))

    # 3. County climate — best-effort; aborts fast if rate-limited.
    print("[climate: counties] Open-Meteo (best-effort)")
    cclimate = fetch_climate(centroids)

    rows = []
    for c in centroids:
        rec = {"level": "county", "geoid": c["geoid"], "name": c["name"]}
        rec.update({k: None for k in ALL_COLS})
        rec.update(cclimate.get(c["geoid"], {}))
        rec.update(nri.get(c["geoid"], {}))
        rows.append(rec)

    df = pd.DataFrame(rows)
    for c in ALL_COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    dtype = {"level": Text(), "geoid": Text(), "name": Text(),
             **{c: Float() for c in ALL_COLS}}
    df.to_sql("weather", engine, if_exists="replace", index=False, dtype=dtype)
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX weather_geoid_idx ON weather (geoid)"))
        conn.execute(text("CREATE INDEX weather_level_idx ON weather (level)"))
        conn.commit()
    print(f"-> loaded 'weather' ({len(df)} county rows, "
          f"{sum(1 for r in rows if r['temp_avg'] is not None)} with climate)")

    # 4. State rows: pop-weighted hazard aggregation, then real state climate.
    add_state_estimates(engine)
    if sclimate:
        with engine.begin() as conn:
            for gid, v in sclimate.items():
                conn.execute(text(
                    "UPDATE weather SET temp_avg=:t, precip_annual=:p, snow_annual=:s "
                    "WHERE level='state' AND geoid=:g"),
                    {"t": v["temp_avg"], "p": v["precip_annual"], "s": v["snow_annual"], "g": gid})
        print(f"  -> set climate on {len(sclimate)} state rows")


if __name__ == "__main__":
    main()
