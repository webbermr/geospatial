"""
Climate backfill — fill the empty temp/precip/snow columns in the `weather`
table (left null when Open-Meteo's free daily quota was exhausted during the
main ingest).

Runs a patient loop: fetch climate for the still-empty rows in small batches,
UPDATE each row as it lands (so progress persists and shows on the map
immediately), and on a rate-limit (429) cool down for a while and resume. Exits
when every weather row has climate, or after MAX_HOURS. Idempotent and
re-runnable — it only touches rows where temp_avg IS NULL.

Usage:
    uv run python scripts/backfill_climate.py
"""

import sys
import time

import requests
from sqlalchemy import create_engine, text

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from ingest_weather import (  # noqa: E402 — reuse config + the daily reducer
    DATABASE_URL, CLIMATE_START, CLIMATE_END, BATCH, _annual,
)

COOLDOWN = 1200      # seconds to wait after a rate-limit (Open-Meteo hourly reset)
GENTLE = 2.0         # seconds between successful calls
MAX_HOURS = 24
GEO = {"county": "counties", "state": "states"}


def pending(engine) -> list[dict]:
    """Weather rows still missing climate, with their centroids."""
    out = []
    for level, tbl in GEO.items():
        sql = (f"SELECT w.geoid, ST_Y(ST_Centroid(g.geom)) AS lat, "
               f"ST_X(ST_Centroid(g.geom)) AS lon "
               f"FROM weather w JOIN {tbl} g ON g.geoid = w.geoid "
               f"WHERE w.level = '{level}' AND w.temp_avg IS NULL")
        with engine.connect() as conn:
            out += [{"level": level, **dict(r._mapping)} for r in conn.execute(text(sql))]
    return out


def fetch(chunk: list[dict]) -> dict[str, dict]:
    r = requests.get("https://archive-api.open-meteo.com/v1/archive", params={
        "latitude": ",".join(f"{c['lat']:.4f}" for c in chunk),
        "longitude": ",".join(f"{c['lon']:.4f}" for c in chunk),
        "start_date": CLIMATE_START, "end_date": CLIMATE_END,
        "daily": "temperature_2m_mean,precipitation_sum,snowfall_sum",
        "temperature_unit": "fahrenheit", "precipitation_unit": "inch", "timezone": "auto",
    }, timeout=60)
    r.raise_for_status()
    results = r.json()
    if isinstance(results, dict):
        results = [results]
    return {c["geoid"]: _annual(res.get("daily", {})) for c, res in zip(chunk, results)}


def save(engine, level: str, geoid: str, v: dict):
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE weather SET temp_avg=:t, precip_annual=:p, snow_annual=:s "
            "WHERE level=:l AND geoid=:g"),
            {"t": v["temp_avg"], "p": v["precip_annual"], "s": v["snow_annual"],
             "l": level, "g": geoid})


def main():
    engine = create_engine(DATABASE_URL)
    t0 = time.monotonic()
    while time.monotonic() - t0 < MAX_HOURS * 3600:
        todo = pending(engine)
        if not todo:
            print("backfill complete — all weather rows have climate", flush=True)
            return
        print(f"[{int((time.monotonic()-t0)/60)}m] {len(todo)} locations still need climate",
              flush=True)
        progressed = False
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            try:
                got = fetch(chunk)
                for c in chunk:
                    if c["geoid"] in got:
                        save(engine, c["level"], c["geoid"], got[c["geoid"]])
                progressed = True
                time.sleep(GENTLE)
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 429:
                    print(f"  rate limited @{i}; cooling down {COOLDOWN}s", flush=True)
                    time.sleep(COOLDOWN)
                else:
                    print(f"  http error @{i}: {e}", flush=True)
                    time.sleep(10)
            except Exception as e:  # noqa: BLE001
                print(f"  error @{i}: {str(e)[:60]}", flush=True)
                time.sleep(10)
        if not progressed:
            print(f"  no progress this pass; cooling down {COOLDOWN}s", flush=True)
            time.sleep(COOLDOWN)
    print("backfill stopped (max hours reached); re-run to continue", flush=True)


if __name__ == "__main__":
    main()
