"""
Health MCP server — CDC PLACES measures over the cleaned PostGIS `health` table.

A SEPARATE server from the census `census-geo` server (mcp_server/server.py),
exposing US health estimates (obesity, diabetes, smoking, ...) at county / place
/ census tract as agent tools. Query logic lives in the shared `health_query`
module (repo root); this file is just the MCP adapter.

Run (stdio, for Claude Code / Desktop):
    uv run python mcp_server/health_server.py
Env:
    PG_DSN  default postgresql://geo:geo@localhost:5432/geo
"""

import os
import sys

# Launched as a script, so add the repo root to import health_query/census_query.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from health_query import _hcompare, _hget, _hrank, _hstats, measure_list

mcp = FastMCP("census-health")


@mcp.tool()
def list_health_measures() -> list[dict]:
    """List the CDC PLACES health measures (key, label, unit). Use the returned
    keys when calling the other tools."""
    return measure_list()


@mcp.tool()
def get_region_health(region: str) -> dict:
    """All health measures for one region — a FIPS geoid (2=state, 5=county,
    7=place, 11=tract) or an exact name (e.g. 'Fairfax County'). Real data is
    county/place/tract; state values are population-weighted estimates."""
    return _hget(region)


@mcp.tool()
def rank_health_regions(measure: str, level: str, order: str = "desc",
                        limit: int = 10, within: str | None = None) -> list[dict]:
    """Top/bottom regions by a health measure. `level` is 'state'|'county'|
    'place'|'tract' (state = derived estimate); `order` is 'desc' (highest) or
    'asc'; `within` optionally scopes to a parent (a state for counties & places,
    a county FIPS for tracts).
    Example: rank_health_regions('obesity', 'county', within='Mississippi')."""
    return _hrank(measure, level, order, limit, within)


@mcp.tool()
def compare_health_regions(regions: list[str], measures: list[str] | None = None) -> list[dict]:
    """Compare several regions (geoids or exact names) across health measures
    (default: all). Example: compare_health_regions(['Fairfax County',
    'McDowell County'], ['obesity','diabetes'])."""
    return _hcompare(regions, measures)


@mcp.tool()
def health_stats(measure: str, level: str, within: str | None = None) -> dict:
    """Distribution of a health measure across a level: count, min, max, mean,
    median. `within` optionally scopes to a parent (e.g. a state for counties)."""
    return _hstats(measure, level, within)


if __name__ == "__main__":
    mcp.run()
