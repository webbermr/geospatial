"""
Earthquake MCP server — USGS catalog (US, M4.5+ since 2000). Query logic lives in
`earthquake_query`. "In region" is a spatial point-in-polygon lookup.

Run:  uv run python mcp_server/earthquake_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from earthquake_query import (
    biggest_quakes as _biggest, quake_stats as _stats, quakes_by_year as _by_year,
    quakes_in_region as _in_region, recent_quakes as _recent,
)

mcp = FastMCP("census-earthquakes")


@mcp.tool()
def biggest_earthquakes(year: int | None = None, min_mag: float = 0, limit: int = 10) -> list[dict]:
    """Strongest US earthquakes by magnitude, optionally within one year."""
    return _biggest(year, min_mag, limit)


@mcp.tool()
def recent_earthquakes(min_mag: float = 0, limit: int = 10) -> list[dict]:
    """Most recent US earthquakes, optionally above a magnitude."""
    return _recent(min_mag, limit)


@mcp.tool()
def earthquakes_in_region(region: str, min_mag: float = 0, year: int | None = None,
                          limit: int = 50) -> dict:
    """Earthquakes inside a region (state/county/place/tract), strongest first.
    `region` is a geoid or exact name; min_mag filters by magnitude. Onshore
    containment only."""
    return _in_region(region, min_mag, year, limit)


@mcp.tool()
def earthquake_stats(region: str | None = None, year: int | None = None) -> dict:
    """Count, max/mean magnitude and deepest quake — nationwide or within a
    region, optionally for one year."""
    return _stats(region, year)


@mcp.tool()
def earthquakes_by_year(order: str = "desc", limit: int = 10) -> list[dict]:
    """Seismically busiest years by quake count (M4.5+), with each year's peak
    magnitude."""
    return _by_year(order, limit)


if __name__ == "__main__":
    mcp.run()
