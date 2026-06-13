"""
Hurricane MCP server — NOAA HURDAT2 best-track storms (2000–2024, Atlantic &
East/Central Pacific). Query logic lives in `hurricane_query`. Saffir-Simpson
category is an integer step: 0=TD, 1=TS, 2..6 = Cat 1..5.

Run:  uv run python mcp_server/hurricane_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from hurricane_query import (
    list_seasons as _list_seasons, season_storms as _season_storms,
    storm_details as _storm_details, storms_affecting as _storms_affecting,
    strongest_storms as _strongest_storms,
)

mcp = FastMCP("census-hurricanes")


@mcp.tool()
def list_seasons(order: str = "desc", limit: int = 10) -> list[dict]:
    """Hurricane seasons ranked by storm count (busiest first by default), with
    the number that reached hurricane strength and the peak wind that year."""
    return _list_seasons(order, limit)


@mcp.tool()
def season_storms(year: int, basin: str | None = None, min_cat: int = 0) -> list[dict]:
    """All storms in one season, strongest first. Optionally restrict to a basin
    ('Atlantic' or 'E. Pacific') or a minimum Saffir-Simpson step (min_cat=2 =
    hurricanes only)."""
    return _season_storms(year, basin, min_cat)


@mcp.tool()
def strongest_storms(year: int | None = None, basin: str | None = None,
                     limit: int = 10) -> list[dict]:
    """Strongest storms by peak sustained wind, optionally within a season and/or
    basin ('Atlantic' | 'E. Pacific')."""
    return _strongest_storms(year, basin, limit)


@mcp.tool()
def storm_details(name: str, year: int | None = None) -> list[dict]:
    """A storm's summary: peak category & wind, basin, start/end dates, number of
    track fixes. A name may match several seasons; pass `year` to disambiguate."""
    return _storm_details(name, year)


@mcp.tool()
def storms_affecting(region: str, year: int | None = None, min_cat: int = 0,
                     limit: int = 50) -> dict:
    """Storms whose track crossed a region (state or county), most recent first.
    `region` is a geoid or exact name; min_cat filters by Saffir-Simpson step
    (2 = hurricanes only, 4 = Cat 3+). Example: storms_affecting('Louisiana', min_cat=4)."""
    return _storms_affecting(region, year, min_cat, limit)


if __name__ == "__main__":
    mcp.run()
