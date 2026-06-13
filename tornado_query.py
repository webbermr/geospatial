"""
Tornado query core — NOAA SPC tornado database (1950–2023) over the `tornadoes`
table. Reuses census_query's DB + region resolution; "in region" is a spatial
track ∩ region-polygon lookup. mag is the (E)F scale 0–5 (-9 = unrated).
"""

from census_query import LEVELS, query, resolve


def _ef(rows: list[dict]) -> list[dict]:
    for r in rows:
        if "mag" in r:
            r["ef"] = f"EF{r['mag']}" if r["mag"] is not None and r["mag"] >= 0 else "unrated"
    return rows


def biggest_tornadoes(year: int | None = None, min_ef: int = 0, limit: int = 10) -> list[dict]:
    """Strongest tornadoes by (E)F rating (ties broken by fatalities), optionally
    within one year."""
    where, params = "WHERE mag >= %s", (min_ef,)
    if year is not None:
        where += " AND yr = %s"
        params += (year,)
    return _ef(query(
        "SELECT mag, fat, inj, len_mi, st, to_char(date, 'YYYY-MM-DD') AS date "
        f"FROM tornadoes {where} ORDER BY mag DESC, fat DESC LIMIT %s", params + (limit,)))


def deadliest_tornadoes(year: int | None = None, limit: int = 10) -> list[dict]:
    """Tornadoes with the most fatalities, optionally within one year."""
    where, params = "WHERE fat > 0", ()
    if year is not None:
        where += " AND yr = %s"
        params += (year,)
    return _ef(query(
        "SELECT mag, fat, inj, len_mi, st, to_char(date, 'YYYY-MM-DD') AS date "
        f"FROM tornadoes {where} ORDER BY fat DESC, mag DESC LIMIT %s", params + (limit,)))


def tornadoes_in_region(region: str, year: int | None = None, min_ef: int = 0,
                        limit: int = 50) -> dict:
    """Tornadoes whose track touches a region (state/county/place/tract), strongest
    first. `region` is a geoid or exact name; min_ef filters by (E)F scale."""
    r = resolve(region)
    table = LEVELS[r["level"]]
    where = "g.geoid = %s AND ST_Intersects(g.geom, t.geom) AND t.mag >= %s"
    params: tuple = (r["geoid"], min_ef)
    if year is not None:
        where += " AND t.yr = %s"
        params += (year,)
    rows = query(
        "SELECT t.mag, t.fat, t.inj, t.len_mi, t.st, to_char(t.date, 'YYYY-MM-DD') AS date "
        f"FROM tornadoes t, {table} g WHERE {where} "
        "ORDER BY t.mag DESC, t.fat DESC LIMIT %s", params + (limit,))
    return {"region": r["name"], "level": r["level"], "count": len(rows), "tornadoes": _ef(rows)}


def tornado_stats(region: str | None = None, year: int | None = None) -> dict:
    """Count, strongest (E)F, and total fatalities — nationwide or within a region,
    optionally for one year."""
    if region:
        r = resolve(region)
        base = f"FROM tornadoes t, {LEVELS[r['level']]} g WHERE g.geoid = %s AND ST_Intersects(g.geom, t.geom)"
        params: tuple = (r["geoid"],)
        scope = r["name"]
    else:
        base, params, scope = "FROM tornadoes t WHERE TRUE", (), "United States"
    if year is not None:
        base += " AND t.yr = %s"
        params += (year,)
    row = query(f"SELECT count(*) AS n, max(t.mag) AS max_ef, sum(t.fat) AS deaths {base}", params)[0]
    return {"scope": scope, **row}


def tornadoes_by_year(order: str = "desc", limit: int = 10) -> list[dict]:
    """Years with the most tornadoes, plus that year's strongest rating and deaths."""
    direction = "DESC" if order.lower() == "desc" else "ASC"
    return query(
        "SELECT yr AS year, count(*) AS tornadoes, max(mag) AS max_ef, sum(fat) AS deaths "
        f"FROM tornadoes GROUP BY yr ORDER BY tornadoes {direction}, yr DESC LIMIT %s", (limit,))
