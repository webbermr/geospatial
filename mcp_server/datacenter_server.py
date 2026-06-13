"""
Data-center MCP server — US data centers from OpenStreetMap (state/county).

A separate server from the others; query logic lives in `datacenter_query`.
OSM coverage is partial (existing facilities only, not planned/exhaustive).

Run:  uv run python mcp_server/datacenter_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from datacenter_query import _dcrank, _dcstats, get_region, list_data_centers as _list

mcp = FastMCP("census-datacenters")


@mcp.tool()
def list_data_centers(region: str, limit: int = 200) -> dict:
    """Data centers within a region (state or county) — a geoid or exact name.
    Returns the total count and each facility's name/operator/coordinates.
    Source: OpenStreetMap (existing, partial coverage)."""
    return _list(region, limit)


@mcp.tool()
def get_region_datacenters(region: str) -> dict:
    """Data-center count plus a sample of facilities for one region."""
    return get_region(region)


@mcp.tool()
def rank_regions_by_datacenters(level: str, order: str = "desc",
                                limit: int = 10, within: str | None = None) -> list[dict]:
    """Top/bottom regions by data-center count. `level` is 'state'|'county';
    `within` scopes counties to a state. Example:
    rank_regions_by_datacenters('county', within='Virginia')."""
    return _dcrank(level, order, limit, within)


@mcp.tool()
def datacenter_stats(level: str, within: str | None = None) -> dict:
    """Summary of data-center counts across a level (regions with data centers,
    total, max, mean). `within` optionally scopes to a parent state."""
    return _dcstats(level, within)


if __name__ == "__main__":
    mcp.run()
