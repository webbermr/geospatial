"""
Data-center query core — counts per region (dc_counts) + facility lookup
(data_centers), over OpenStreetMap data. Reuses census_query's DB + resolution.
Available at state/county (facilities are assigned to their county).
"""

from census_query import query, resolve, _prefix, LEVELS

DC_METRICS = {"dc_count": ("Data centers (count)", "facilities")}
DC_LEVELS = {"state", "county"}


def _check_level(level: str):
    if level not in DC_LEVELS:
        raise ValueError(f"data centers are available at {sorted(DC_LEVELS)}; got {level!r}")


def measure_list() -> list[dict]:
    return [{"key": k, "label": lbl, "unit": u} for k, (lbl, u) in DC_METRICS.items()]


def _region_filter(r: dict) -> tuple[str, tuple]:
    """SQL predicate selecting data_centers within a resolved region."""
    if r["level"] == "state":
        return "state_geoid = %s", (r["geoid"],)
    if r["level"] == "county":
        return "county_geoid = %s", (r["geoid"],)
    # place/tract: scope to the containing state as a coarse fallback
    return "state_geoid = %s", (r["geoid"][:2],)


def list_data_centers(region: str, limit: int = 200) -> dict:
    """Facilities within a region, plus the total count for the region."""
    r = resolve(region)
    where, params = _region_filter(r)
    facs = query(f"SELECT osm_id, name, operator, lat, lon, county_geoid "
                 f"FROM data_centers WHERE {where} ORDER BY name NULLS LAST LIMIT %s",
                 params + (limit,))
    total = query(f"SELECT count(*) AS n FROM data_centers WHERE {where}", params)[0]["n"]
    return {"region": r["name"], "level": r["level"], "count": total,
            "data_centers": facs}


def get_region(region: str) -> dict:
    """Data-center count + a sample of facilities for one region."""
    out = list_data_centers(region, limit=25)
    out["sample"] = out.pop("data_centers")
    return out


def _dcrank(level: str, order: str = "desc", limit: int = 10,
            within: str | None = None) -> list[dict]:
    _check_level(level)
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, level)
    where = "WHERE d.level = %s AND d.dc_count IS NOT NULL"
    params: tuple = (level,)
    if prefix:
        where += " AND d.geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT d.geoid, g.name, d.dc_count AS value "
           f"FROM dc_counts d JOIN {LEVELS[level]} g ON g.geoid = d.geoid "
           f"{where} ORDER BY d.dc_count {direction} LIMIT %s")
    return query(sql, params + (limit,))


def _dcstats(level: str, within: str | None = None) -> dict:
    _check_level(level)
    prefix = _prefix(within, level)
    where = "WHERE level = %s AND dc_count IS NOT NULL"
    params: tuple = (level,)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT count(*) AS regions_with_data_centers, sum(dc_count) AS total, "
           f"max(dc_count) AS max, avg(dc_count)::float AS mean FROM dc_counts {where}")
    return query(sql, params)[0]
