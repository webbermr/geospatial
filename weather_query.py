"""
Weather query core — climate normals + FEMA NRI hazard risk over the `weather`
table, plus live FEMA NFHL flood-zone lookup.

A separate registry/module (exposed via its own MCP server) that reuses
census_query's DB helper, name resolution, and parent-prefix scoping. Weather
metrics are at state/county (state = population-weighted estimate); flood_zones
is queried live from FEMA's National Flood Hazard Layer.
"""

import requests

from census_query import query, resolve, _prefix  # reuse DB + resolution

# key -> (label, unit). Climate (Open-Meteo) + NRI hazard risk scores (0-100).
WEATHER_METRICS = {
    "temp_avg":            ("Avg annual temperature", "°F"),
    "precip_annual":       ("Annual precipitation", "in"),
    "snow_annual":         ("Annual snowfall", "in"),
    "riverine_flood_risk": ("Riverine flood risk", "score 0-100"),
    "coastal_flood_risk":  ("Coastal flood risk", "score 0-100"),
    "hurricane_risk":      ("Hurricane risk", "score 0-100"),
    "tornado_risk":        ("Tornado risk", "score 0-100"),
    "heat_wave_risk":      ("Heat-wave risk", "score 0-100"),
    "wildfire_risk":       ("Wildfire risk", "score 0-100"),
    "winter_weather_risk": ("Winter-weather risk", "score 0-100"),
}
WEATHER_COLS = ", ".join(WEATHER_METRICS)
WEATHER_LEVELS = {"state", "county"}   # state = population-weighted estimate

# FEMA National Flood Hazard Layer — flood-zone polygons (layer 28).
NFHL = ("https://hazards.fema.gov/arcgis/rest/services/public/NFHL/"
        "MapServer/28/query")
# High-risk Special Flood Hazard Area zone codes (the 1%-annual / 100-yr floodplain).
HIGH_RISK_ZONES = {"A", "AE", "AH", "AO", "AR", "A99", "V", "VE"}


def _check_measure(measure: str):
    if measure not in WEATHER_METRICS:
        raise ValueError(f"unknown weather metric {measure!r}; see list_weather_metrics()")


def _check_level(level: str):
    if level not in WEATHER_LEVELS:
        raise ValueError(f"weather is available at {sorted(WEATHER_LEVELS)}; got {level!r}")


def measure_list() -> list[dict]:
    """The weather metrics available, with units."""
    return [{"key": k, "label": lbl, "unit": u} for k, (lbl, u) in WEATHER_METRICS.items()]


def _wget(region: str) -> dict:
    r = resolve(region)
    if r["level"] not in WEATHER_LEVELS:
        raise ValueError(f"no weather data at {r['level']} level for {region!r}; "
                         f"weather is state/county only")
    rows = query(f"SELECT geoid, name, {WEATHER_COLS} FROM weather WHERE geoid = %s", (r["geoid"],))
    if not rows:
        raise ValueError(f"no weather data for {region!r}")
    return {"level": r["level"], **rows[0]}


def _wrank(measure: str, level: str, order: str, limit: int, within: str | None) -> list[dict]:
    _check_measure(measure)
    _check_level(level)
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, level)
    where = f"WHERE level = %s AND {measure} IS NOT NULL"
    params: tuple = (level,)
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT geoid, name, {measure} AS value FROM weather "
           f"{where} ORDER BY {measure} {direction} LIMIT %s")
    return query(sql, params + (limit,))


def _wcompare(regions: list[str], measures: list[str] | None) -> list[dict]:
    measures = measures or list(WEATHER_METRICS)
    for m in measures:
        _check_measure(m)
    cols = ", ".join(measures)
    out = []
    for region in regions:
        r = resolve(region)
        if r["level"] not in WEATHER_LEVELS:
            raise ValueError(f"no weather data at {r['level']} level for {region!r}")
        row = query(f"SELECT geoid, name, {cols} FROM weather WHERE geoid = %s", (r["geoid"],))[0]
        out.append({"level": r["level"], **row})
    return out


def _wstats(measure: str, level: str, within: str | None) -> dict:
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
           f"FROM weather {where}")
    return query(sql, params)[0]


def flood_zones(region: str) -> dict:
    """FEMA NFHL flood zones intersecting a region's centroid — a live lookup of
    whether the place sits in a mapped floodplain. `region` is a geoid or name."""
    r = resolve(region)
    row = query(f"SELECT name, ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lon "
                f"FROM {_TABLES[r['level']]} WHERE geoid = %s", (r["geoid"],))[0]
    feats = requests.get(NFHL, params={
        "geometry": f"{row['lon']},{row['lat']}", "geometryType": "esriGeometryPoint",
        "inSR": 4326, "spatialRel": "esriSpatialRelIntersects",
        "outFields": "FLD_ZONE,ZONE_SUBTY", "returnGeometry": "false", "f": "json",
    }, headers={"User-Agent": "almanac/1.0"}, timeout=60).json().get("features", [])
    zones = sorted({f["attributes"].get("FLD_ZONE") for f in feats if f["attributes"].get("FLD_ZONE")})
    high = [z for z in zones if z in HIGH_RISK_ZONES]
    return {
        "region": row["name"], "level": r["level"],
        "flood_zones_at_center": zones,
        "in_high_risk_floodplain": bool(high),
        "note": ("Zones at the region's geographic center, from FEMA's National "
                 "Flood Hazard Layer. A/AE/V/VE = high-risk (1%-annual floodplain); "
                 "X = minimal. A region can contain many zones; this samples the center."),
    }


_TABLES = {"state": "states", "county": "counties", "place": "places", "tract": "tracts"}
