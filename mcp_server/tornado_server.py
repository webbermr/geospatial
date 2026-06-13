"""
Tornado MCP server — NOAA SPC tornado database (1950–2023). Query logic lives in
`tornado_query`. mag is the (E)F scale 0–5 (-9 = unrated).

Run:  uv run python mcp_server/tornado_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from tornado_query import (
    biggest_tornadoes as _biggest, deadliest_tornadoes as _deadliest,
    tornado_stats as _stats, tornadoes_by_year as _by_year, tornadoes_in_region as _in_region,
)

mcp = FastMCP("census-tornadoes")


@mcp.tool()
def biggest_tornadoes(year: int | None = None, min_ef: int = 0, limit: int = 10) -> list[dict]:
    """Strongest US tornadoes by (E)F rating (ties broken by fatalities), optionally
    within one year."""
    return _biggest(year, min_ef, limit)


@mcp.tool()
def deadliest_tornadoes(year: int | None = None, limit: int = 10) -> list[dict]:
    """Tornadoes with the most fatalities, optionally within one year."""
    return _deadliest(year, limit)


@mcp.tool()
def tornadoes_in_region(region: str, year: int | None = None, min_ef: int = 0,
                        limit: int = 50) -> dict:
    """Tornadoes whose track touches a region (state/county/place/tract), strongest
    first. region = geoid or exact name; min_ef filters by (E)F scale (e.g. 4 = EF4+)."""
    return _in_region(region, year, min_ef, limit)


@mcp.tool()
def tornado_stats(region: str | None = None, year: int | None = None) -> dict:
    """Count, strongest (E)F and total fatalities — nationwide or within a region,
    optionally for one year."""
    return _stats(region, year)


@mcp.tool()
def tornadoes_by_year(order: str = "desc", limit: int = 10) -> list[dict]:
    """Years with the most tornadoes, plus that year's strongest rating and deaths."""
    return _by_year(order, limit)


if __name__ == "__main__":
    mcp.run()
