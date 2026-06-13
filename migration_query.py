"""
Migration query core — IRS county-to-county migration (2021→2022) over the
`migration_flows` table (directed origin→destination edges, households moved).
Reuses census_query helpers. Region may be a county or a whole state (flows that
cross the state line); intra-region moves are excluded.
"""

from census_query import LEVELS, query, resolve, _prefix


def _scope(region: str):
    """Return (predicate, param, resolved) where the predicate matches a geoid to
    the region: '= geoid' for a county, 'LIKE SS%' for a state."""
    r = resolve(region)
    if r["level"] == "county":
        return "= %s", r["geoid"], r
    if r["level"] == "state":
        return "LIKE %s", r["geoid"] + "%", r
    raise ValueError(f"migration is county/state only; {region!r} is a {r['level']}")


def top_migration_flows(region: str, direction: str = "in", limit: int = 15) -> dict:
    """Top counties people moved from (direction='in') or to (direction='out') for a
    region, by households. `region` is a geoid or exact name (county or state)."""
    if direction not in ("in", "out"):
        raise ValueError("direction must be 'in' or 'out'")
    pred, param, r = _scope(region)
    self_col, other_col = ("dest_geoid", "orig_geoid") if direction == "in" else ("orig_geoid", "dest_geoid")
    # self side in region, other side outside it (exclude internal moves)
    not_pred = "NOT LIKE %s" if "LIKE" in pred else "<> %s"
    rows = query(
        f"SELECT m.{other_col} AS geoid, co.name, sum(m.households)::bigint AS households "
        f"FROM migration_flows m JOIN counties co ON co.geoid = m.{other_col} "
        f"WHERE m.{self_col} {pred} AND m.{other_col} {not_pred} "
        "GROUP BY m.{0}, co.name ORDER BY households DESC LIMIT %s".format(other_col),
        (param, param, limit))
    return {"region": r["name"], "level": r["level"], "direction": direction, "flows": rows}


def migration_stats(region: str) -> dict:
    """Inbound, outbound and net migration (households) for a region — county or
    state. Net positive = more households moved in than out."""
    pred, param, r = _scope(region)
    not_pred = "NOT LIKE %s" if "LIKE" in pred else "<> %s"
    inflow = query(f"SELECT COALESCE(sum(households), 0) AS h FROM migration_flows "
                   f"WHERE dest_geoid {pred} AND orig_geoid {not_pred}", (param, param))[0]["h"]
    outflow = query(f"SELECT COALESCE(sum(households), 0) AS h FROM migration_flows "
                    f"WHERE orig_geoid {pred} AND dest_geoid {not_pred}", (param, param))[0]["h"]
    return {"region": r["name"], "level": r["level"], "inflow_households": int(inflow),
            "outflow_households": int(outflow), "net_households": int(inflow - outflow)}


def rank_net_migration(order: str = "desc", limit: int = 10, within: str | None = None) -> list[dict]:
    """Counties ranked by net migration (households in − out). desc = biggest gainers,
    asc = biggest losers. `within` scopes to a state. Returns geoids for map highlight."""
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, "county")
    where, params = "", ()
    if prefix:
        where = "WHERE co.geoid LIKE %s"
        params = (f"{prefix}%",)
    return query(
        "WITH ins AS (SELECT dest_geoid g, sum(households) h FROM migration_flows GROUP BY dest_geoid), "
        "outs AS (SELECT orig_geoid g, sum(households) h FROM migration_flows GROUP BY orig_geoid) "
        "SELECT co.geoid, co.name, "
        "COALESCE(ins.h, 0)::bigint AS inflow, COALESCE(outs.h, 0)::bigint AS outflow, "
        "(COALESCE(ins.h, 0) - COALESCE(outs.h, 0))::bigint AS net "
        "FROM counties co LEFT JOIN ins ON ins.g = co.geoid LEFT JOIN outs ON outs.g = co.geoid "
        f"{where} ORDER BY net {direction} LIMIT %s", params + (limit,))
