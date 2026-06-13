"""
Shared census query core — the cleaned PostGIS dataset as plain functions.

This is the single source of truth for querying the 13 derived/cleaned metrics
(population, density, income, poverty, % uninsured, ...) at three geographic
levels (state / county / tract). Both the MCP server (`mcp_server/server.py`)
and the chat backend (`app/chat.py`) import these functions, so the SQL lives
in exactly one place.

Env:
    PG_DSN  default postgresql://geo:geo@localhost:5432/geo
    (a SQLAlchemy-style DATABASE_URL is also accepted and normalized)
"""

import os

import psycopg
from psycopg.rows import dict_row

# psycopg wants a libpq DSN; accept either PG_DSN or a SQLAlchemy-style URL.
PG_DSN = os.environ.get("PG_DSN") or \
    os.environ.get("DATABASE_URL", "postgresql://geo:geo@localhost:5432/geo") \
    .replace("postgresql+psycopg://", "postgresql://")

LEVELS = {"state": "states", "county": "counties", "tract": "tracts", "place": "places"}

# Time dimension. History (metrics_history table) covers state & county across
# these ACS 5-year vintages; the main tables hold the latest year + geometry.
YEARS = [2013, 2018, 2023]
LATEST_YEAR = 2023
HIST_LEVELS = {"state", "county"}

# key -> (label, unit). These are the columns in every level's table.
METRICS = {
    "pop":              ("Population (2020 census)", "people"),
    "density":          ("Population density", "people/sq mi"),
    "income":           ("Median household income", "USD"),
    "home_value":       ("Median home value", "USD"),
    "rent":             ("Median gross rent", "USD/month"),
    "poverty_rate":     ("Poverty rate", "percent"),
    "homeownership":    ("Homeownership rate", "percent"),
    "unemployment":     ("Unemployment rate", "percent"),
    "uninsured_rate":   ("Without health insurance", "percent"),
    "pct_bachelors":    ("Bachelor's degree or higher", "percent"),
    "pct_foreign_born": ("Foreign-born", "percent"),
    "median_age":       ("Median age", "years"),
    "pop_acs":          ("Population (ACS estimate)", "people"),
    # ---- Tier 1 additions -------------------------------------------------
    "mean_commute":        ("Mean travel time to work", "minutes"),
    "pct_work_from_home":  ("Work from home", "percent"),
    "rent_burden":         ("Renters paying 30%+ of income", "percent"),
    "pct_broadband":       ("Households with broadband", "percent"),
    "pct_hispanic":        ("Hispanic or Latino", "percent"),
    "pct_white":           ("White (non-Hispanic)", "percent"),
    "pct_black":           ("Black (non-Hispanic)", "percent"),
    "pct_asian":           ("Asian (non-Hispanic)", "percent"),
    "gini":                ("Income inequality (Gini index)", "index 0-1"),
}
METRIC_COLS = ", ".join(METRICS)

# Columns present in metrics_history (everything except the non-ACS pop/density,
# which aren't vintage-specific).
HIST_COLS = [k for k in METRICS if k not in ("pop", "density")]
HIST_COL_SQL = ", ".join(HIST_COLS)


# ---- DB helpers ------------------------------------------------------------
def query(sql: str, params: tuple = ()) -> list[dict]:
    with psycopg.connect(PG_DSN) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def level_of(geoid: str) -> str:
    return {2: "state", 5: "county", 7: "place", 11: "tract"}.get(len(geoid), "")


def _check_level(level: str):
    if level not in LEVELS:
        raise ValueError(f"level must be one of {list(LEVELS)}; got {level!r}")


def _check_metric(metric: str):
    if metric not in METRICS:
        raise ValueError(f"unknown metric {metric!r}; see list_metrics()")


def _check_year(year: int):
    if year not in YEARS:
        raise ValueError(f"year must be one of {YEARS}; got {year!r}")


def _is_history(level: str, year: int | None) -> bool:
    """True if this query should read the metrics_history table (a past
    vintage), False to use the current main table. Raises if a historical year
    is requested at a level without history (tract/place)."""
    if year is None or year == LATEST_YEAR:
        return False
    _check_year(year)
    if level not in HIST_LEVELS:
        raise ValueError(
            f"time-series is only available at {sorted(HIST_LEVELS)} level; "
            f"{level!r} has the latest year ({LATEST_YEAR}) only")
    return True


def _check_hist_metric(metric: str):
    if metric not in HIST_COLS:
        raise ValueError(f"{metric!r} is not vintage-specific; only {LATEST_YEAR} is available")


def resolve(region: str) -> dict:
    """Resolve a geoid (digits) or an exact region name to one row."""
    region = region.strip()
    if region.isdigit():
        level = level_of(region)
        if not level:
            raise ValueError(f"{region!r} is not a 2/5/7/11-digit FIPS geoid")
        rows = query(f"SELECT geoid, name FROM {LEVELS[level]} WHERE geoid = %s", (region,))
        if not rows:
            raise ValueError(f"no {level} with geoid {region}")
        return {"level": level, **rows[0]}
    # name match across all levels (case-insensitive, exact)
    matches = []
    for level, table in LEVELS.items():
        for r in query(f"SELECT geoid, name FROM {table} WHERE lower(name) = lower(%s)", (region,)):
            matches.append({"level": level, **r})
    if not matches:
        raise ValueError(f"no region named {region!r}; try search_regions()")
    # Prefer the coarsest geography on a cross-level tie ('Mississippi' -> state,
    # not the city of Mississippi). Places rank below county/state.
    rank = {"state": 0, "county": 1, "place": 2, "tract": 3}
    matches.sort(key=lambda m: rank[m["level"]])
    coarsest = matches[0]["level"]
    group = [m for m in matches if m["level"] == coarsest]
    if len(group) == 1:
        return group[0]
    opts = ", ".join(f"{m['name']} ({m['level']} {m['geoid']})" for m in group[:8])
    raise ValueError(f"{region!r} is ambiguous among {coarsest}s: {opts}. Pass a geoid instead.")


def _prefix(within: str | None, level: str) -> str | None:
    """Resolve `within` to a geoid prefix, scoping a name to the PARENT level
    (state for county ranking, county for tract ranking) to avoid name clashes
    like the several counties named 'Texas'."""
    if within is None:
        return None
    within = within.strip()
    if within.isdigit():
        return within
    parent = {"county": "state", "tract": "county", "place": "state"}.get(level)
    if not parent:
        raise ValueError(f"'{level}' has no parent level to scope by; omit 'within' or pass a FIPS prefix")
    rows = query(f"SELECT geoid, name FROM {LEVELS[parent]} WHERE lower(name) = lower(%s)", (within,))
    if not rows:
        raise ValueError(f"no {parent} named {within!r}; try search_regions(level='{parent}')")
    if len(rows) > 1:
        opts = ", ".join(f"{r['name']} ({r['geoid']})" for r in rows[:8])
        raise ValueError(f"{within!r} matches multiple {parent}s: {opts}. Pass a FIPS code.")
    return rows[0]["geoid"]


# ---- Core logic (plain functions, unit-testable) ---------------------------
def metric_list() -> list[dict]:
    """The metrics available for every region, with units."""
    return [{"key": k, "label": lbl, "unit": u} for k, (lbl, u) in METRICS.items()]


def _get_region(region: str, year: int | None = None) -> dict:
    r = resolve(region)
    if _is_history(r["level"], year):
        row = query(f"SELECT geoid, name, {HIST_COL_SQL} FROM metrics_history "
                    f"WHERE level=%s AND geoid=%s AND year=%s",
                    (r["level"], r["geoid"], year))[0]
        return {"level": r["level"], "year": year, "pop": None, "density": None, **row}
    rows = query(f"SELECT geoid, name, {METRIC_COLS} FROM {LEVELS[r['level']]} WHERE geoid = %s",
                 (r["geoid"],))
    return {"level": r["level"], "year": LATEST_YEAR, **rows[0]}


def _search(q: str, level: str | None, limit: int) -> list[dict]:
    tables = [LEVELS[level]] if level else LEVELS.values()
    levels = [level] if level else LEVELS.keys()
    out = []
    for lv, table in zip(levels, tables):
        for r in query(f"SELECT geoid, name FROM {table} WHERE name ILIKE %s ORDER BY name LIMIT %s",
                        (f"%{q}%", limit)):
            out.append({"level": lv, **r})
    return out[:limit]


def _rank(metric: str, level: str, order: str, limit: int, within: str | None,
          year: int | None = None) -> list[dict]:
    _check_metric(metric)
    _check_level(level)
    direction = "DESC" if order.lower() == "desc" else "ASC"
    prefix = _prefix(within, level)
    if _is_history(level, year):
        _check_hist_metric(metric)
        table, where, params = "metrics_history", "WHERE level=%s AND year=%s", (level, year)
        where += f" AND {metric} IS NOT NULL"
    else:
        table, where, params = LEVELS[level], f"WHERE {metric} IS NOT NULL", ()
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT geoid, name, {metric} AS value FROM {table} "
           f"{where} ORDER BY {metric} {direction} LIMIT %s")
    return query(sql, params + (limit,))


def _compare(regions: list[str], metrics: list[str] | None,
             year: int | None = None) -> list[dict]:
    metrics = metrics or list(METRICS)
    for m in metrics:
        _check_metric(m)
    cols = ", ".join(metrics)
    out = []
    for region in regions:
        r = resolve(region)
        if _is_history(r["level"], year):
            for m in metrics:
                _check_hist_metric(m)
            row = query(f"SELECT geoid, name, {cols} FROM metrics_history "
                        f"WHERE level=%s AND geoid=%s AND year=%s",
                        (r["level"], r["geoid"], year))[0]
            out.append({"level": r["level"], "year": year, **row})
        else:
            row = query(f"SELECT geoid, name, {cols} FROM {LEVELS[r['level']]} WHERE geoid = %s",
                        (r["geoid"],))[0]
            out.append({"level": r["level"], "year": LATEST_YEAR, **row})
    return out


def _stats(metric: str, level: str, within: str | None, year: int | None = None) -> dict:
    _check_metric(metric)
    _check_level(level)
    prefix = _prefix(within, level)
    if _is_history(level, year):
        _check_hist_metric(metric)
        table, where, params = "metrics_history", "WHERE level=%s AND year=%s", (level, year)
        where += f" AND {metric} IS NOT NULL"
    else:
        table, where, params = LEVELS[level], f"WHERE {metric} IS NOT NULL", ()
    if prefix:
        where += " AND geoid LIKE %s"
        params = params + (f"{prefix}%",)
    sql = (f"SELECT count(*) AS n, min({metric}) AS min, max({metric}) AS max, "
           f"avg({metric})::float AS mean, "
           f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {metric})::float AS median "
           f"FROM {table} {where}")
    return query(sql, params)[0]


def metric_timeseries(region: str, metric: str) -> dict:
    """A metric's value at each available vintage for one region. State/county
    return all of YEARS (from metrics_history); other levels return the latest
    point only. Powers 'change over time' answers and line charts."""
    _check_metric(metric)
    r = resolve(region)
    label, unit = METRICS[metric]
    if r["level"] in HIST_LEVELS and metric in HIST_COLS:
        rows = query(f"SELECT year, {metric} AS value FROM metrics_history "
                     f"WHERE level=%s AND geoid=%s ORDER BY year",
                     (r["level"], r["geoid"]))
        series = [{"year": row["year"], "value": row["value"]} for row in rows]
    else:
        val = query(f"SELECT {metric} AS value FROM {LEVELS[r['level']]} WHERE geoid=%s",
                    (r["geoid"],))[0]["value"]
        series = [{"year": LATEST_YEAR, "value": val}]
    return {"level": r["level"], "geoid": r["geoid"], "name": r["name"],
            "metric": metric, "label": label, "unit": unit, "series": series}
