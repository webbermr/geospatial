"""
Health query core — CDC PLACES measures over the `health` PostGIS table.

A separate registry/module from census_query (health is a distinct source and is
exposed via its own MCP server), but it reuses census_query's DB helper, name
resolution, and parent-prefix scoping — same database, same geoids, no
duplicated SQL plumbing. Health is available at county/place/tract (CDC PLACES
publishes no state-level estimates).
"""

from census_query import query, resolve, _prefix, LEVELS  # reuse DB + resolution

# key -> (label, MeasureId, unit). Crude prevalence, percent of adults.
HEALTH_MEASURES = {
    "obesity":          ("Obesity", "OBESITY", "percent"),
    "diabetes":         ("Diabetes", "DIABETES", "percent"),
    "bphigh":           ("High blood pressure", "BPHIGH", "percent"),
    "smoking":          ("Current smoking", "CSMOKING", "percent"),
    "no_activity":      ("No leisure-time physical activity", "LPA", "percent"),
    "mental_distress":  ("Frequent mental distress", "MHLTH", "percent"),
    "poor_health":      ("Fair/poor self-rated health", "GHLTH", "percent"),
    "asthma":           ("Current asthma", "CASTHMA", "percent"),
    "copd":             ("COPD", "COPD", "percent"),
    "uninsured_adults": ("No health insurance (adults 18-64)", "ACCESS2", "percent"),
    "checkup":          ("Routine checkup in past year", "CHECKUP", "percent"),
    "disability":       ("Any disability", "DISABILITY", "percent"),
}
HEALTH_COLS = ", ".join(HEALTH_MEASURES)
# CDC PLACES publishes county/place/tract; state is a population-weighted
# estimate we derive from tracts (see scripts/ingest_health.add_state_estimates).
HEALTH_LEVELS = {"state", "county", "place", "tract"}


def _check_measure(measure: str):
    if measure not in HEALTH_MEASURES:
        raise ValueError(f"unknown health measure {measure!r}; see list_health_measures()")


def _check_level(level: str):
    if level not in HEALTH_LEVELS:
        raise ValueError(f"health is available at {sorted(HEALTH_LEVELS)}; got {level!r}")


def measure_list() -> list[dict]:
    """The health measures available, with units."""
    return [{"key": k, "label": lbl, "unit": u} for k, (lbl, _mid, u) in HEALTH_MEASURES.items()]


def _hget(region: str) -> dict:
    """All health measures for one region (county/place/tract)."""
    r = resolve(region)
    if r["level"] not in HEALTH_LEVELS:
        raise ValueError(f"no health data at {r['level']} level for {region!r}; "
                         f"health is county/place/tract only")
    rows = query(f"SELECT geoid, name, {HEALTH_COLS} FROM health WHERE geoid = %s", (r["geoid"],))
    if not rows:
        raise ValueError(f"no health data for {region!r}")
    return {"level": r["level"], **rows[0]}


def _hrank(measure: str, level: str, order: str, limit: int, within: str | None) -> list[dict]:
    _check_measure(measure)
    _check_level(level)
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, level)
    where = f"WHERE level = %s AND {measure} IS NOT NULL"
    params: tuple = (level,)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT geoid, name, {measure} AS value FROM health "
           f"{where} ORDER BY {measure} {direction} LIMIT %s")
    return query(sql, params + (limit,))


def _hcompare(regions: list[str], measures: list[str] | None) -> list[dict]:
    measures = measures or list(HEALTH_MEASURES)
    for m in measures:
        _check_measure(m)
    cols = ", ".join(measures)
    out = []
    for region in regions:
        r = resolve(region)
        if r["level"] not in HEALTH_LEVELS:
            raise ValueError(f"no health data at {r['level']} level for {region!r}")
        row = query(f"SELECT geoid, name, {cols} FROM health WHERE geoid = %s", (r["geoid"],))[0]
        out.append({"level": r["level"], **row})
    return out


def _hstats(measure: str, level: str, within: str | None) -> dict:
    _check_measure(measure)
    _check_level(level)
    prefix = _prefix(within, level)
    where = f"WHERE level = %s AND {measure} IS NOT NULL"
    params: tuple = (level,)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT count(*) AS n, min({measure}) AS min, max({measure}) AS max, "
           f"avg({measure})::float AS mean, "
           f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {measure})::float AS median "
           f"FROM health {where}")
    return query(sql, params)[0]
