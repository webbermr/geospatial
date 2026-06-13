"""
Election MCP server — US presidential results (2012/2016/2020/2024) at
state/county. Query logic lives in `election_query`. margin = Dem−Rep points.

Run:  uv run python mcp_server/election_server.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.server.fastmcp import FastMCP

from election_query import (
    _ecompare, _erank, _estats, list_election_years as _years,
    region_results as _region_results,
)

mcp = FastMCP("census-elections")


@mcp.tool()
def list_election_years() -> list[int]:
    """The presidential election years available (2012, 2016, 2020, 2024)."""
    return _years()


@mcp.tool()
def region_results(region: str) -> dict:
    """How a region (state or county) voted across all four elections — votes,
    shares, margin (Dem−Rep points), and winner per year. `region` is a geoid or
    exact name."""
    return _region_results(region)


@mcp.tool()
def rank_election_regions(metric: str, level: str, year: int, order: str = "desc",
                          limit: int = 10, within: str | None = None) -> list[dict]:
    """Top/bottom regions by an election metric ('margin' (Dem−Rep points),
    'pct_dem', 'pct_gop', 'total_votes') for a year. `level` is 'state'|'county';
    `within` scopes counties to a state. Example: most-Democratic counties =
    rank_election_regions('margin','county',2024,'desc',within='Texas')."""
    return _erank(metric, level, year, order, limit, within)


@mcp.tool()
def compare_election_regions(regions: list[str], year: int,
                             metrics: list[str] | None = None) -> list[dict]:
    """Compare regions (geoids or exact names) for one election year across
    metrics (default: all)."""
    return _ecompare(regions, year, metrics)


@mcp.tool()
def election_stats(metric: str, level: str, year: int, within: str | None = None) -> dict:
    """Distribution of an election metric across a level for a year: count, min,
    max, mean. `within` optionally scopes to a parent state."""
    return _estats(metric, level, year, within)


if __name__ == "__main__":
    mcp.run()
