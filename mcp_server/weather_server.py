"""
Weather MCP server — climate normals, FEMA NRI hazard risk, and live FEMA NFHL
flood-zone lookup over the cleaned PostGIS dataset.

A SEPARATE server from census-geo and census-health, exposing weather/climate
and flood data at state/county (state = population-weighted estimate). Query
logic lives in the shared `weather_query` module; this is the MCP adapter.

Run (stdio, for Claude Code / Desktop):
    uv run python mcp_server/weather_server.py
Env:
    PG_DSN  default postgresql://geo:geo@localhost:5432/geo
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from weather_query import (
    _wcompare, _wget, _wrank, _wstats, measure_list,
    flood_zones as _flood_zones,
)

mcp = FastMCP("census-weather")


@mcp.tool()
def list_weather_metrics() -> list[dict]:
    """List the weather/climate/hazard metrics (key, label, unit): climate
    normals (temperature, precipitation, snowfall) and FEMA National Risk Index
    hazard scores (flood, hurricane, tornado, heat wave, wildfire, winter)."""
    return measure_list()


@mcp.tool()
def get_region_weather(region: str) -> dict:
    """All weather metrics for one region (state or county) — a FIPS geoid or
    exact name. State values are population-weighted estimates."""
    return _wget(region)


@mcp.tool()
def rank_weather_regions(measure: str, level: str, order: str = "desc",
                         limit: int = 10, within: str | None = None) -> list[dict]:
    """Top/bottom regions by a weather metric. `level` is 'state'|'county';
    `order` is 'desc' (highest) or 'asc'; `within` optionally scopes counties to
    a state. Example: rank_weather_regions('coastal_flood_risk','county',within='Florida')."""
    return _wrank(measure, level, order, limit, within)


@mcp.tool()
def compare_weather_regions(regions: list[str], measures: list[str] | None = None) -> list[dict]:
    """Compare regions (geoids or exact names) across weather metrics
    (default: all). state/county only."""
    return _wcompare(regions, measures)


@mcp.tool()
def weather_stats(measure: str, level: str, within: str | None = None) -> dict:
    """Distribution of a weather metric across a level: count, min, max, mean,
    median. `within` optionally scopes to a parent (e.g. a state for counties)."""
    return _wstats(measure, level, within)


@mcp.tool()
def flood_zones(region: str) -> dict:
    """FEMA National Flood Hazard Layer flood zones at a region's center — use to
    answer 'is <place> in a flood zone / floodplain'. Returns the zone codes and
    whether it's a high-risk (1%-annual) floodplain. `region` is a geoid or name
    (works for any level: state/county/place/tract)."""
    return _flood_zones(region)


if __name__ == "__main__":
    mcp.run()
