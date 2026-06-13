"""
Earthquake query core — USGS catalog (US, M4.5+ since 2000) over the
`earthquakes` table. Reuses census_query's DB + region resolution; "quakes in
<region>" is a spatial point-in-polygon against state/county/place/tract geom.
"""

from census_query import LEVELS, query, resolve


def biggest_quakes(year: int | None = None, min_mag: float = 0, limit: int = 10) -> list[dict]:
    """Strongest earthquakes by magnitude, optionally within one year."""
    where, params = "WHERE mag >= %s", (min_mag,)
    if year is not None:
        where += " AND EXTRACT(year FROM time) = %s"
        params += (year,)
    return query(
        "SELECT mag, depth_km, place, to_char(time, 'YYYY-MM-DD') AS date "
        f"FROM earthquakes {where} ORDER BY mag DESC, time DESC LIMIT %s", params + (limit,))


def recent_quakes(min_mag: float = 0, limit: int = 10) -> list[dict]:
    """Most recent earthquakes (optionally above a magnitude)."""
    return query(
        "SELECT mag, depth_km, place, to_char(time, 'YYYY-MM-DD') AS date "
        "FROM earthquakes WHERE mag >= %s ORDER BY time DESC LIMIT %s", (min_mag, limit))


def quakes_in_region(region: str, min_mag: float = 0, year: int | None = None,
                     limit: int = 50) -> dict:
    """Earthquakes located inside a region (state/county/place/tract), strongest
    first. `region` is a geoid or exact name. Onshore containment only (offshore
    quakes just beyond a coastline aren't "inside" the polygon)."""
    r = resolve(region)
    table = LEVELS[r["level"]]
    where = "g.geoid = %s AND ST_Contains(g.geom, e.geom) AND e.mag >= %s"
    params: tuple = (r["geoid"], min_mag)
    if year is not None:
        where += " AND EXTRACT(year FROM e.time) = %s"
        params += (year,)
    rows = query(
        "SELECT e.mag, e.depth_km, e.place, to_char(e.time, 'YYYY-MM-DD') AS date "
        f"FROM earthquakes e, {table} g WHERE {where} "
        "ORDER BY e.mag DESC, e.time DESC LIMIT %s", params + (limit,))
    return {"region": r["name"], "level": r["level"], "count": len(rows), "quakes": rows}


def quake_stats(region: str | None = None, year: int | None = None) -> dict:
    """Summary stats — count, max/mean magnitude, deepest — nationwide or within
    a region, optionally for one year."""
    if region:
        r = resolve(region)
        base = f"FROM earthquakes e, {LEVELS[r['level']]} g WHERE g.geoid = %s AND ST_Contains(g.geom, e.geom)"
        params: tuple = (r["geoid"],)
        scope = r["name"]
    else:
        base, params, scope = "FROM earthquakes e WHERE TRUE", (), "United States"
    if year is not None:
        base += " AND EXTRACT(year FROM e.time) = %s"
        params += (year,)
    row = query(
        "SELECT count(*) AS n, max(e.mag) AS max_mag, avg(e.mag)::float AS mean_mag, "
        f"max(e.depth_km) AS deepest_km {base}", params)[0]
    return {"scope": scope, **row}


def quakes_by_year(order: str = "desc", limit: int = 10) -> list[dict]:
    """Seismically busiest years by quake count (M4.5+), with that year's max
    magnitude."""
    direction = "DESC" if order.lower() == "desc" else "ASC"
    return query(
        "SELECT EXTRACT(year FROM time)::int AS year, count(*) AS quakes, max(mag) AS max_mag "
        f"FROM earthquakes GROUP BY year ORDER BY quakes {direction}, year DESC LIMIT %s", (limit,))
