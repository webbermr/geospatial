"""
Election query core — county/state US presidential results for 2012/2016/2020/
2024, over the `elections` table. Reuses census_query's DB + name resolution.

margin = pct_dem − pct_gop in percentage points (positive = Democratic, negative
= Republican).
"""

from census_query import query, resolve, _prefix

ELECTION_YEARS = [2012, 2016, 2020, 2024]
LATEST_ELECTION = 2024
# metric key -> (label, unit)
ELECTION_METRICS = {
    "margin":      ("Margin (Dem−Rep)", "points"),
    "pct_dem":     ("Democratic vote share", "percent"),
    "pct_gop":     ("Republican vote share", "percent"),
    "total_votes": ("Total votes", "votes"),
}
EL_COLS = "votes_dem, votes_gop, total_votes, pct_dem, pct_gop, margin, winner"
EL_LEVELS = {"state", "county"}


def _check_metric(metric: str):
    if metric not in ELECTION_METRICS:
        raise ValueError(f"unknown election metric {metric!r}; one of {list(ELECTION_METRICS)}")


def _check_level(level: str):
    if level not in EL_LEVELS:
        raise ValueError(f"elections are available at {sorted(EL_LEVELS)}; got {level!r}")


def _check_year(year: int):
    if year not in ELECTION_YEARS:
        raise ValueError(f"year must be one of {ELECTION_YEARS}; got {year!r}")


def list_election_years() -> list[int]:
    return list(ELECTION_YEARS)


def region_results(region: str) -> dict:
    """One region's results across all four elections (for 'how did X vote')."""
    r = resolve(region)
    if r["level"] not in EL_LEVELS:
        raise ValueError(f"no election data at {r['level']} level for {region!r}; "
                         f"elections are state/county")
    rows = query(f"SELECT year, {EL_COLS} FROM elections WHERE geoid = %s ORDER BY year",
                 (r["geoid"],))
    return {"region": r["name"], "level": r["level"], "results": rows}


def _erank(metric: str, level: str, year: int, order: str = "desc",
           limit: int = 10, within: str | None = None) -> list[dict]:
    _check_metric(metric)
    _check_level(level)
    _check_year(year)
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, level)
    where = f"WHERE level = %s AND year = %s AND {metric} IS NOT NULL"
    params: tuple = (level, year)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT geoid, name, {metric} AS value, winner FROM elections "
           f"{where} ORDER BY {metric} {direction} LIMIT %s")
    return query(sql, params + (limit,))


def _ecompare(regions: list[str], year: int, metrics: list[str] | None = None) -> list[dict]:
    _check_year(year)
    metrics = metrics or list(ELECTION_METRICS)
    for m in metrics:
        _check_metric(m)
    cols = ", ".join(metrics)
    out = []
    for region in regions:
        r = resolve(region)
        if r["level"] not in EL_LEVELS:
            raise ValueError(f"no election data at {r['level']} level for {region!r}")
        rows = query(f"SELECT geoid, name, {cols}, winner FROM elections "
                     f"WHERE geoid = %s AND year = %s", (r["geoid"], year))
        if rows:
            out.append({"level": r["level"], "year": year, **rows[0]})
    return out


def _estats(metric: str, level: str, year: int, within: str | None = None) -> dict:
    _check_metric(metric)
    _check_level(level)
    _check_year(year)
    prefix = _prefix(within, level)
    where = f"WHERE level = %s AND year = %s AND {metric} IS NOT NULL"
    params: tuple = (level, year)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT count(*) AS n, min({metric}) AS min, max({metric}) AS max, "
           f"avg({metric})::float AS mean FROM elections {where}")
    return query(sql, params)[0]
