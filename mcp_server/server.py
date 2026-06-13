"""
Census MCP server — query the cleaned PostGIS dataset conversationally.

Exposes the 13 derived/cleaned metrics (population, density, income, poverty,
% uninsured, ...) at three geographic levels (state / county / tract) as MCP
tools, so an agent can ask "top 10 highest-poverty counties in Texas" without
knowing Census variable codes.

The query logic lives in the shared `census_query` module (repo root) so it is
single-sourced with the web app's chat backend; this file is just the MCP
adapter that wraps those plain functions as tools.

Run (stdio, for Claude Code / Desktop):
    uv run python mcp_server/server.py
Env:
    PG_DSN  default postgresql://geo:geo@localhost:5432/geo
"""

import os
import sys

# This file is launched as a script (see .mcp.json), so its own directory — not
# the repo root — is on sys.path. Add the repo root so `census_query` imports.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from census_query import (
    _check_level, _compare, _get_region, _rank, _search, _stats,
    metric_list, metric_timeseries as _timeseries,
)

mcp = FastMCP("census-geo")


@mcp.tool()
def list_metrics() -> list[dict]:
    """List the metrics available for every region, with units.
    Use the returned `key` values when calling other tools."""
    return metric_list()


@mcp.tool()
def search_regions(query: str, level: str | None = None, limit: int = 20) -> list[dict]:
    """Find regions by (partial) name. Optionally restrict to a level
    ('state' | 'county' | 'tract'). Returns geoid, name, and level for each."""
    if level:
        _check_level(level)
    return _search(query, level, limit)


@mcp.tool()
def get_region(region: str, year: int | None = None) -> dict:
    """All metrics for one region. `region` is a FIPS geoid (2=state, 5=county,
    7=place, 11=tract) or an exact region name (e.g. 'Virginia', 'Fairfax
    County'). `year` (2013/2018/2023) selects a past ACS vintage at state/county
    level (default: latest)."""
    return _get_region(region, year)


@mcp.tool()
def rank_regions(metric: str, level: str, order: str = "desc",
                 limit: int = 10, within: str | None = None,
                 year: int | None = None) -> list[dict]:
    """Top/bottom regions by a metric. `level` is the geography to rank
    ('state'|'county'|'place'|'tract'); `order` is 'desc' (highest) or 'asc';
    `within` optionally scopes to a parent (a state name/FIPS for counties &
    places, a county FIPS for tracts); `year` (2013/2018/2023) selects a past
    vintage (state/county only). Example: rank_regions('income','place',
    within='Texas'); rank_regions('poverty_rate','county',year=2013)."""
    return _rank(metric, level, order, limit, within, year)


@mcp.tool()
def compare_regions(regions: list[str], metrics: list[str] | None = None,
                    year: int | None = None) -> list[dict]:
    """Compare several regions (geoids or exact names) across metrics
    (default: all). `year` (2013/2018/2023) selects a past vintage at
    state/county level. Example: compare_regions(['Virginia','Maryland'],
    ['income','poverty_rate'])."""
    return _compare(regions, metrics, year)


@mcp.tool()
def metric_stats(metric: str, level: str, within: str | None = None,
                 year: int | None = None) -> dict:
    """Distribution of a metric across a level: count, min, max, mean, median.
    `within` optionally scopes to a parent prefix (e.g. a state for counties);
    `year` (2013/2018/2023) selects a past vintage (state/county only)."""
    return _stats(metric, level, within, year)


@mcp.tool()
def metric_timeseries(region: str, metric: str) -> dict:
    """A metric's value at each available ACS vintage (2013/2018/2023) for one
    region — use for change-over-time questions. State & county return the full
    series; other levels return the latest year only. Example:
    metric_timeseries('West Virginia', 'income')."""
    return _timeseries(region, metric)


if __name__ == "__main__":
    mcp.run()
