"""
Power-plant query core — WRI Global Power Plant Database (US) over the
`power_plants` table. Reuses census_query's DB + region resolution; "in region"
is a spatial point-in-polygon, and capacity rollups join plants to states.
"""

from census_query import LEVELS, query, resolve


def _region(region: str):
    r = resolve(region)
    return r, f"FROM power_plants p, {LEVELS[r['level']]} g WHERE g.geoid = %s AND ST_Contains(g.geom, p.geom)", (r["geoid"],)


def biggest_plants(fuel: str | None = None, region: str | None = None, limit: int = 10) -> list[dict]:
    """Largest power plants by capacity (MW), optionally filtered to a fuel and/or
    a region (state/county/place/tract)."""
    if region:
        _, base, params = _region(region)
    else:
        base, params = "FROM power_plants p WHERE p.capacity_mw IS NOT NULL", ()
    if fuel:
        base += " AND p.fuel ILIKE %s"
        params += (fuel,)
    return query(f"SELECT p.name, p.fuel, p.capacity_mw AS mw {base} "
                 "ORDER BY p.capacity_mw DESC NULLS LAST LIMIT %s", params + (limit,))


def plants_in_region(region: str, fuel: str | None = None, min_mw: float = 0, limit: int = 50) -> dict:
    """Power plants inside a region, largest first. Optional fuel and minimum-MW filters."""
    r, base, params = _region(region)
    base += " AND p.capacity_mw >= %s"
    params += (min_mw,)
    if fuel:
        base += " AND p.fuel ILIKE %s"
        params += (fuel,)
    rows = query(f"SELECT p.name, p.fuel, p.capacity_mw AS mw {base} "
                 "ORDER BY p.capacity_mw DESC NULLS LAST LIMIT %s", params + (limit,))
    return {"region": r["name"], "level": r["level"], "count": len(rows), "plants": rows}


def capacity_by_fuel(region: str | None = None) -> dict:
    """Plant count and total capacity (MW) grouped by fuel — nationwide or within a region."""
    if region:
        r, base, params = _region(region)
        scope = r["name"]
    else:
        base, params, scope = "FROM power_plants p WHERE TRUE", (), "United States"
    rows = query(f"SELECT p.fuel, count(*) AS plants, round(sum(p.capacity_mw)::numeric, 0)::bigint AS total_mw "
                 f"{base} GROUP BY p.fuel ORDER BY total_mw DESC NULLS LAST", params)
    return {"scope": scope, "by_fuel": rows}


def rank_states_by_capacity(fuel: str | None = None, order: str = "desc", limit: int = 10) -> list[dict]:
    """States ranked by total generating capacity (MW), optionally for one fuel.
    Returns geoids so the map can highlight them."""
    direction = "DESC" if order.lower() == "desc" else "ASC"
    where, params = "", ()
    if fuel:
        where = "WHERE p.fuel ILIKE %s"
        params = (fuel,)
    return query(
        "SELECT s.geoid, s.name, count(*) AS plants, round(sum(p.capacity_mw)::numeric, 0)::bigint AS total_mw "
        f"FROM power_plants p JOIN states s ON ST_Contains(s.geom, p.geom) {where} "
        f"GROUP BY s.geoid, s.name ORDER BY total_mw {direction} NULLS LAST LIMIT %s", params + (limit,))
