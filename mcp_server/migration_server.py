"""
Migration MCP server — IRS county-to-county migration (2021→2022). Query logic
lives in `migration_query`. Counts are households (tax returns).

Run:  uv run python mcp_server/migration_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from migration_query import (
    migration_stats as _stats, rank_net_migration as _rank_net,
    top_migration_flows as _top_flows,
)

mcp = FastMCP("census-migration")


@mcp.tool()
def top_migration_flows(region: str, direction: str = "in", limit: int = 15) -> dict:
    """Top counties people moved FROM (direction='in') or TO (direction='out') for a
    region (county or state), by households. `region` is a geoid or exact name."""
    return _top_flows(region, direction, limit)


@mcp.tool()
def migration_stats(region: str) -> dict:
    """Inbound, outbound and net migration (households) for a region (county or
    state). Net positive = net gain of households."""
    return _stats(region)


@mcp.tool()
def rank_net_migration(order: str = "desc", limit: int = 10, within: str | None = None) -> list[dict]:
    """Counties ranked by net migration (households in − out): desc = biggest
    gainers, asc = biggest losers. `within` scopes to a state."""
    return _rank_net(order, limit, within)


if __name__ == "__main__":
    mcp.run()
