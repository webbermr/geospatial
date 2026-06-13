"""
Hurricane query core — NOAA HURDAT2 best-track storms (2000–2024, Atlantic &
East/Central Pacific) over the `hurricanes` table. Reuses census_query's DB and
region resolution; spatial "which storms crossed <region>" uses the track_geom
LineString against state/county polygons.

Saffir-Simpson category is stored as an integer step: 0=TD, 1=TS, 2..6 = Cat 1..5.
"""

import datetime as dt

from census_query import LEVELS, query, resolve

BASINS = ("Atlantic", "E. Pacific")
CAT_LABELS = {0: "Tropical Depression", 1: "Tropical Storm", 2: "Cat 1",
              3: "Cat 2", 4: "Cat 3", 5: "Cat 4", 6: "Cat 5"}


def _label(rows: list[dict]) -> list[dict]:
    """Attach a human Saffir-Simpson label next to the numeric max_cat."""
    for r in rows:
        if "max_cat" in r:
            r["category"] = CAT_LABELS.get(r["max_cat"], "?")
    return rows


def _check_basin(basin: str | None):
    if basin is not None and basin not in BASINS:
        raise ValueError(f"basin must be one of {BASINS}; got {basin!r}")


def list_seasons(order: str = "desc", limit: int = 10) -> list[dict]:
    """Seasons ranked by storm count (busiest first by default): named storms,
    how many reached hurricane strength, and the peak wind that year."""
    direction = "DESC" if order.lower() == "desc" else "ASC"
    return query(
        "SELECT year, count(*) AS storms, "
        "sum((max_cat >= 2)::int) AS hurricanes, max(max_wind) AS peak_wind_kt "
        f"FROM hurricanes GROUP BY year ORDER BY storms {direction}, year DESC LIMIT %s",
        (limit,))


def season_storms(year: int, basin: str | None = None, min_cat: int = 0) -> list[dict]:
    """Every storm in one season (optionally one basin / a minimum category),
    strongest first."""
    _check_basin(basin)
    where, params = "WHERE year = %s AND max_cat >= %s", (year, min_cat)
    if basin:
        where += " AND basin = %s"
        params += (basin,)
    return _label(query(
        f"SELECT storm_id, name, year, basin, max_wind, max_cat FROM hurricanes "
        f"{where} ORDER BY max_wind DESC", params))


def strongest_storms(year: int | None = None, basin: str | None = None,
                     limit: int = 10) -> list[dict]:
    """Strongest storms by peak wind, optionally within a season and/or basin."""
    _check_basin(basin)
    where, params = "WHERE TRUE", ()
    if year is not None:
        where += " AND year = %s"
        params += (year,)
    if basin:
        where += " AND basin = %s"
        params += (basin,)
    return _label(query(
        f"SELECT storm_id, name, year, basin, max_wind, max_cat FROM hurricanes "
        f"{where} ORDER BY max_wind DESC, year DESC LIMIT %s", params + (limit,)))


def storm_details(name: str, year: int | None = None) -> list[dict]:
    """One storm's summary (peak category/wind, basin, start & end dates, # of
    fixes). Name may match several seasons; pass `year` to disambiguate."""
    where, params = "WHERE lower(name) = lower(%s)", (name,)
    if year is not None:
        where += " AND year = %s"
        params += (year,)
    rows = query(
        "SELECT storm_id, name, year, basin, max_wind, max_cat, npts, "
        "(track->0->>2)::float AS t_start, (track->-1->>2)::float AS t_end "
        f"FROM hurricanes {where} ORDER BY year DESC", params)
    for r in rows:
        base = dt.datetime(r["year"], 1, 1)   # t_hours are measured from Jan 1
        r["start_date"] = (base + dt.timedelta(hours=r.pop("t_start"))).date().isoformat()
        r["end_date"] = (base + dt.timedelta(hours=r.pop("t_end"))).date().isoformat()
        r["category"] = CAT_LABELS.get(r["max_cat"], "?")
    return rows


def storms_affecting(region: str, year: int | None = None, min_cat: int = 0,
                     limit: int = 50) -> dict:
    """Storms whose track crossed a region (state or county), most recent first.
    `region` is a geoid or exact name; `min_cat` filters by Saffir-Simpson step
    (e.g. 2 = hurricanes only). Uses the track LineString ∩ region polygon."""
    r = resolve(region)
    if r["level"] not in ("state", "county"):
        raise ValueError(f"storm-crossing lookup is state/county only; {region!r} is a {r['level']}")
    table = LEVELS[r["level"]]
    where = ("g.geoid = %s AND h.track_geom IS NOT NULL "
             "AND ST_Intersects(g.geom, h.track_geom) AND h.max_cat >= %s")
    params: tuple = (r["geoid"], min_cat)
    if year is not None:
        where += " AND h.year = %s"
        params += (year,)
    rows = query(
        "SELECT h.storm_id, h.name, h.year, h.basin, h.max_wind, h.max_cat "
        f"FROM hurricanes h, {table} g WHERE {where} "
        "ORDER BY h.year DESC, h.max_wind DESC LIMIT %s", params + (limit,))
    return {"region": r["name"], "level": r["level"], "count": len(rows), "storms": _label(rows)}
