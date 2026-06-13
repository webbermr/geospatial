"""
Power-plant MCP server — WRI Global Power Plant Database (US). Query logic lives
in `powerplant_query`. Capacity is in megawatts (MW).

Run:  uv run python mcp_server/powerplant_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from powerplant_query import (
    biggest_plants as _biggest, capacity_by_fuel as _by_fuel,
    plants_in_region as _in_region, rank_states_by_capacity as _rank_states,
)

mcp = FastMCP("census-powerplants")


@mcp.tool()
def biggest_plants(fuel: str | None = None, region: str | None = None, limit: int = 10) -> list[dict]:
    """Largest US power plants by capacity (MW), optionally filtered to a fuel
    (e.g. 'Nuclear', 'Solar', 'Gas', 'Coal', 'Hydro', 'Wind') and/or a region."""
    return _biggest(fuel, region, limit)


@mcp.tool()
def plants_in_region(region: str, fuel: str | None = None, min_mw: float = 0, limit: int = 50) -> dict:
    """Power plants inside a region (state/county/place/tract), largest first, with
    optional fuel and minimum-capacity (min_mw) filters."""
    return _in_region(region, fuel, min_mw, limit)


@mcp.tool()
def capacity_by_fuel(region: str | None = None) -> dict:
    """Plant count and total capacity (MW) grouped by fuel — nationwide (omit region)
    or within a region."""
    return _by_fuel(region)


@mcp.tool()
def rank_states_by_capacity(fuel: str | None = None, order: str = "desc", limit: int = 10) -> list[dict]:
    """States ranked by total generating capacity (MW), optionally for one fuel
    (e.g. most solar capacity)."""
    return _rank_states(fuel, order, limit)


if __name__ == "__main__":
    mcp.run()
