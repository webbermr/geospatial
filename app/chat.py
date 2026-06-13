"""
Chat backend — natural-language census Q&A over the PostGIS dataset.

A single endpoint, POST /api/chat, runs an Anthropic tool-use loop: Claude calls
the census query tools (the same plain functions the MCP server exposes, from
`census_query`) to fetch real numbers, then delivers its answer by calling the
terminal `render_answer` tool. That tool's validated input — a markdown summary,
a required table, optional charts, and an optional map highlight — is returned to
the frontend as JSON.

Env:
    ANTHROPIC_API_KEY   required for /api/chat (endpoint 503s without it)
    CHAT_MODEL          default claude-opus-4-8
"""

import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import census_query as cq
import health_query as hq
import weather_query as wq
import datacenter_query as dq
import election_query as eq
import hurricane_query as hu
import earthquake_query as qk
import tornado_query as tq
import powerplant_query as pp
import migration_query as mg

router = APIRouter()

MODEL = os.environ.get("CHAT_MODEL", "claude-opus-4-8")
MAX_TURNS = 8  # bound the agent loop (tool round-trips) to keep cost predictable

# Built lazily so the app still boots (and the map still serves) without a key.
_client = None


def _get_client():
    global _client
    if _client is None:
        try:
            import anthropic
        except ImportError:  # pragma: no cover - dependency missing
            raise HTTPException(503, "anthropic SDK not installed; run `uv sync`")
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise HTTPException(
                503, "ANTHROPIC_API_KEY is not set; chat is unavailable "
                     "(the map still works without it)."
            )
        _client = anthropic.Anthropic(api_key=key)
    return _client


# ---- Tools exposed to Claude ----------------------------------------------
# Data tools mirror census_query's functions 1:1. render_answer is the terminal
# presentation tool — when Claude calls it, the loop ends and its input is the
# response payload.
_LEVEL_ENUM = list(cq.LEVELS)            # state | county | place | tract
_METRIC_ENUM = list(cq.METRICS)          # income, poverty_rate, ...
_YEAR_ENUM = list(cq.YEARS)              # 2013 | 2018 | 2023 (state/county history)
_YEAR_PROP = {"type": "integer", "enum": _YEAR_ENUM,
              "description": "ACS vintage; state/county only. Omit for latest (2023)."}
_HMEASURE_ENUM = list(hq.HEALTH_MEASURES)         # obesity, diabetes, ...
_HLEVEL_ENUM = ["state", "county", "place", "tract"]  # state = derived estimate
_WMEASURE_ENUM = list(wq.WEATHER_METRICS)         # temp_avg, riverine_flood_risk, ...
_WLEVEL_ENUM = ["state", "county"]                # weather is state/county only
_EMETRIC_ENUM = list(eq.ELECTION_METRICS)         # margin, pct_dem, pct_gop, total_votes
_EYEAR_ENUM = list(eq.ELECTION_YEARS)             # 2012, 2016, 2020, 2024
_SC_LEVEL_ENUM = ["state", "county"]              # data centers + elections: state/county

DATA_TOOLS = [
    {
        "name": "list_metrics",
        "description": "List the available metrics with their keys, labels, and "
                       "units. Use the returned keys when calling other tools.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_regions",
        "description": "Find regions by (partial) name. Optionally restrict to a "
                       "level. Returns geoid, name, and level for each — use this "
                       "to resolve names to geoids for counties/tracts.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "level": {"type": "string", "enum": _LEVEL_ENUM},
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_region",
        "description": "All metrics for one region, given a FIPS geoid "
                       "(2=state, 5=county, 7=place, 11=tract) or an exact region name.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}, "year": _YEAR_PROP},
            "required": ["region"],
        },
    },
    {
        "name": "rank_regions",
        "description": "Top/bottom regions by a metric. order is 'desc' (highest) "
                       "or 'asc' (lowest). within optionally scopes to a parent "
                       "(state for counties & places, county FIPS for tracts). "
                       "level 'place' = cities/towns.",
        "input_schema": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": _METRIC_ENUM},
                "level": {"type": "string", "enum": _LEVEL_ENUM},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "limit": {"type": "integer"},
                "within": {"type": "string"},
                "year": _YEAR_PROP,
            },
            "required": ["metric", "level"],
        },
    },
    {
        "name": "compare_regions",
        "description": "Compare several regions (geoids or exact names) across one "
                       "or more metrics (default: all).",
        "input_schema": {
            "type": "object",
            "properties": {
                "regions": {"type": "array", "items": {"type": "string"}},
                "metrics": {"type": "array", "items": {"type": "string", "enum": _METRIC_ENUM}},
                "year": _YEAR_PROP,
            },
            "required": ["regions"],
        },
    },
    {
        "name": "metric_stats",
        "description": "Distribution of a metric across a level: count, min, max, "
                       "mean, median. within optionally scopes to a parent.",
        "input_schema": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": _METRIC_ENUM},
                "level": {"type": "string", "enum": _LEVEL_ENUM},
                "within": {"type": "string"},
                "year": _YEAR_PROP,
            },
            "required": ["metric", "level"],
        },
    },
    {
        "name": "metric_timeseries",
        "description": "A metric's value at each ACS vintage (2013/2018/2023) for "
                       "one region — use for change-over-time / trend questions. "
                       "State & county return the full series; other levels the "
                       "latest year only. Pair with a 'line' chart.",
        "input_schema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"},
                "metric": {"type": "string", "enum": _METRIC_ENUM},
            },
            "required": ["region", "metric"],
        },
    },
    # ---- Health tools (CDC PLACES; county/place/tract only) ----
    {
        "name": "list_health_measures",
        "description": "List the available CDC PLACES health measures (key, label, unit).",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_region_health",
        "description": "All health measures for one region (county/place/tract) — "
                       "a geoid or exact name. No state-level health data.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        },
    },
    {
        "name": "rank_health_regions",
        "description": "Top/bottom regions by a health measure (obesity, diabetes, "
                       "etc.). within scopes to a parent (state for counties/places, "
                       "county FIPS for tracts). Health is county/place/tract only.",
        "input_schema": {
            "type": "object",
            "properties": {
                "measure": {"type": "string", "enum": _HMEASURE_ENUM},
                "level": {"type": "string", "enum": _HLEVEL_ENUM},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "limit": {"type": "integer"},
                "within": {"type": "string"},
            },
            "required": ["measure", "level"],
        },
    },
    {
        "name": "compare_health_regions",
        "description": "Compare regions (geoids or exact names) across health "
                       "measures (default: all). county/place/tract only.",
        "input_schema": {
            "type": "object",
            "properties": {
                "regions": {"type": "array", "items": {"type": "string"}},
                "measures": {"type": "array", "items": {"type": "string", "enum": _HMEASURE_ENUM}},
            },
            "required": ["regions"],
        },
    },
    {
        "name": "health_stats",
        "description": "Distribution of a health measure across a level: count, "
                       "min, max, mean, median. within optionally scopes to a parent.",
        "input_schema": {
            "type": "object",
            "properties": {
                "measure": {"type": "string", "enum": _HMEASURE_ENUM},
                "level": {"type": "string", "enum": _HLEVEL_ENUM},
                "within": {"type": "string"},
            },
            "required": ["measure", "level"],
        },
    },
    # ---- Weather/climate/flood tools (state/county; state = estimate) ----
    {
        "name": "list_weather_metrics",
        "description": "List the weather metrics (key, label, unit): climate "
                       "normals (temperature, precipitation, snowfall) and FEMA "
                       "hazard risk scores (flood, hurricane, tornado, etc.).",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_region_weather",
        "description": "All weather metrics for one region (state or county) — "
                       "a geoid or exact name.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        },
    },
    {
        "name": "rank_weather_regions",
        "description": "Top/bottom regions by a weather metric (temperature, "
                       "precipitation, flood/hurricane/tornado risk, etc.). within "
                       "scopes counties to a state. state/county only.",
        "input_schema": {
            "type": "object",
            "properties": {
                "measure": {"type": "string", "enum": _WMEASURE_ENUM},
                "level": {"type": "string", "enum": _WLEVEL_ENUM},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "limit": {"type": "integer"},
                "within": {"type": "string"},
            },
            "required": ["measure", "level"],
        },
    },
    {
        "name": "compare_weather_regions",
        "description": "Compare regions (geoids or exact names) across weather "
                       "metrics (default: all). state/county only.",
        "input_schema": {
            "type": "object",
            "properties": {
                "regions": {"type": "array", "items": {"type": "string"}},
                "measures": {"type": "array", "items": {"type": "string", "enum": _WMEASURE_ENUM}},
            },
            "required": ["regions"],
        },
    },
    {
        "name": "weather_stats",
        "description": "Distribution of a weather metric across a level: count, "
                       "min, max, mean, median. within optionally scopes to a parent.",
        "input_schema": {
            "type": "object",
            "properties": {
                "measure": {"type": "string", "enum": _WMEASURE_ENUM},
                "level": {"type": "string", "enum": _WLEVEL_ENUM},
                "within": {"type": "string"},
            },
            "required": ["measure", "level"],
        },
    },
    {
        "name": "flood_zones",
        "description": "Whether a region sits in a FEMA flood zone / floodplain "
                       "(live National Flood Hazard Layer lookup at its center). "
                       "Use for 'is X in a flood zone' questions. Any level.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        },
    },
    # ---- Data-center tools (OpenStreetMap; state/county) ----
    {
        "name": "list_data_centers",
        "description": "Data centers within a region (state/county) — geoid or "
                       "name. Returns the count + each facility's name/operator/"
                       "coords. Source: OpenStreetMap (existing, partial coverage).",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["region"],
        },
    },
    {
        "name": "rank_regions_by_datacenters",
        "description": "Top/bottom regions by data-center count. level 'state'|"
                       "'county'; within scopes counties to a state.",
        "input_schema": {
            "type": "object",
            "properties": {
                "level": {"type": "string", "enum": _SC_LEVEL_ENUM},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "limit": {"type": "integer"}, "within": {"type": "string"},
            },
            "required": ["level"],
        },
    },
    {
        "name": "datacenter_stats",
        "description": "Summary of data-center counts across a level (regions with "
                       "data centers, total, max, mean). within scopes to a state.",
        "input_schema": {
            "type": "object",
            "properties": {"level": {"type": "string", "enum": _SC_LEVEL_ENUM},
                           "within": {"type": "string"}},
            "required": ["level"],
        },
    },
    # ---- Election tools (presidential 2012/2016/2020/2024; state/county) ----
    {
        "name": "region_results",
        "description": "How a region (state/county) voted across all four "
                       "elections — votes, shares, margin (Dem−Rep points), winner "
                       "per year. Use for 'how did X vote' / trend questions.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        },
    },
    {
        "name": "rank_election_regions",
        "description": "Top/bottom regions by an election metric for a year. "
                       "metric: margin (Dem−Rep points; desc=most Dem, asc=most "
                       "Rep), pct_dem, pct_gop, total_votes. level 'state'|'county'; "
                       "within scopes counties to a state.",
        "input_schema": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": _EMETRIC_ENUM},
                "level": {"type": "string", "enum": _SC_LEVEL_ENUM},
                "year": {"type": "integer", "enum": _EYEAR_ENUM},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "limit": {"type": "integer"}, "within": {"type": "string"},
            },
            "required": ["metric", "level", "year"],
        },
    },
    {
        "name": "compare_election_regions",
        "description": "Compare regions (geoids or names) for one election year "
                       "across election metrics (default: all).",
        "input_schema": {
            "type": "object",
            "properties": {
                "regions": {"type": "array", "items": {"type": "string"}},
                "year": {"type": "integer", "enum": _EYEAR_ENUM},
                "metrics": {"type": "array", "items": {"type": "string", "enum": _EMETRIC_ENUM}},
            },
            "required": ["regions", "year"],
        },
    },
    {
        "name": "election_stats",
        "description": "Distribution of an election metric across a level for a "
                       "year: count, min, max, mean. within scopes to a state.",
        "input_schema": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": _EMETRIC_ENUM},
                "level": {"type": "string", "enum": _SC_LEVEL_ENUM},
                "year": {"type": "integer", "enum": _EYEAR_ENUM},
                "within": {"type": "string"},
            },
            "required": ["metric", "level", "year"],
        },
    },
    # ---- Hurricane tools (NOAA HURDAT2; 2000–2024; Atlantic & E. Pacific) ----
    {
        "name": "list_hurricane_seasons",
        "description": "Hurricane seasons ranked by storm count (busiest first), "
                       "with hurricane count and peak wind per year. Use for "
                       "'busiest/worst seasons' questions.",
        "input_schema": {
            "type": "object",
            "properties": {"order": {"type": "string", "enum": ["desc", "asc"]},
                           "limit": {"type": "integer"}},
        },
    },
    {
        "name": "season_storms",
        "description": "Every storm in one season, strongest first. Optional "
                       "basin ('Atlantic'|'E. Pacific') and min_cat (Saffir-Simpson "
                       "step: 0=TD,1=TS,2..6=Cat 1..5; min_cat=2 = hurricanes only).",
        "input_schema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer"},
                "basin": {"type": "string", "enum": list(hu.BASINS)},
                "min_cat": {"type": "integer"},
            },
            "required": ["year"],
        },
    },
    {
        "name": "strongest_storms",
        "description": "Strongest storms by peak sustained wind, optionally within "
                       "a season and/or basin.",
        "input_schema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer"},
                "basin": {"type": "string", "enum": list(hu.BASINS)},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "storm_details",
        "description": "A storm's summary: peak category & wind, basin, start/end "
                       "dates, number of fixes. A name may match several seasons; "
                       "pass year to disambiguate.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "year": {"type": "integer"}},
            "required": ["name"],
        },
    },
    {
        "name": "storms_affecting",
        "description": "Storms whose track crossed a region (state or county), most "
                       "recent first. region = geoid or exact name. min_cat filters "
                       "by Saffir-Simpson step (2 = hurricanes, 4 = Cat 3+). Use for "
                       "'hurricanes that hit X' questions.",
        "input_schema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"},
                "year": {"type": "integer"},
                "min_cat": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["region"],
        },
    },
    # ---- Earthquake tools (USGS; US M4.5+ since 2000) -----------------------
    {
        "name": "biggest_earthquakes",
        "description": "Strongest US earthquakes by magnitude, optionally within "
                       "one year or above a minimum magnitude.",
        "input_schema": {
            "type": "object",
            "properties": {"year": {"type": "integer"}, "min_mag": {"type": "number"},
                           "limit": {"type": "integer"}},
        },
    },
    {
        "name": "recent_earthquakes",
        "description": "Most recent US earthquakes, optionally above a magnitude.",
        "input_schema": {
            "type": "object",
            "properties": {"min_mag": {"type": "number"}, "limit": {"type": "integer"}},
        },
    },
    {
        "name": "earthquakes_in_region",
        "description": "Earthquakes located inside a region (state/county/place/tract), "
                       "strongest first. region = geoid or exact name; min_mag filters "
                       "by magnitude. Use for 'earthquakes in X' questions. Onshore only.",
        "input_schema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"}, "min_mag": {"type": "number"},
                "year": {"type": "integer"}, "limit": {"type": "integer"},
            },
            "required": ["region"],
        },
    },
    {
        "name": "earthquake_stats",
        "description": "Count, max/mean magnitude and deepest quake — nationwide "
                       "(omit region) or within a region, optionally for one year.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}, "year": {"type": "integer"}},
        },
    },
    {
        "name": "earthquakes_by_year",
        "description": "Seismically busiest years by quake count (M4.5+), with each "
                       "year's peak magnitude.",
        "input_schema": {
            "type": "object",
            "properties": {"order": {"type": "string", "enum": ["desc", "asc"]},
                           "limit": {"type": "integer"}},
        },
    },
    # ---- Tornado tools (NOAA SPC; 1950–2023) --------------------------------
    {
        "name": "biggest_tornadoes",
        "description": "Strongest tornadoes by (E)F rating (ties broken by deaths), "
                       "optionally within a year or above a minimum (E)F (min_ef).",
        "input_schema": {
            "type": "object",
            "properties": {"year": {"type": "integer"}, "min_ef": {"type": "integer"},
                           "limit": {"type": "integer"}},
        },
    },
    {
        "name": "deadliest_tornadoes",
        "description": "Tornadoes with the most fatalities, optionally within a year.",
        "input_schema": {
            "type": "object",
            "properties": {"year": {"type": "integer"}, "limit": {"type": "integer"}},
        },
    },
    {
        "name": "tornadoes_in_region",
        "description": "Tornadoes whose track touched a region (state/county/place/"
                       "tract), strongest first. region = geoid or exact name; min_ef "
                       "filters by (E)F (4 = EF4+). Use for 'tornadoes in X'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"}, "year": {"type": "integer"},
                "min_ef": {"type": "integer"}, "limit": {"type": "integer"},
            },
            "required": ["region"],
        },
    },
    {
        "name": "tornado_stats",
        "description": "Count, strongest (E)F and total fatalities — nationwide (omit "
                       "region) or within a region, optionally for one year.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}, "year": {"type": "integer"}},
        },
    },
    {
        "name": "tornadoes_by_year",
        "description": "Years with the most tornadoes, plus that year's strongest "
                       "rating and deaths.",
        "input_schema": {
            "type": "object",
            "properties": {"order": {"type": "string", "enum": ["desc", "asc"]},
                           "limit": {"type": "integer"}},
        },
    },
    # ---- Power-plant tools (WRI; US) ----------------------------------------
    {
        "name": "biggest_plants",
        "description": "Largest US power plants by capacity (MW), optionally filtered "
                       "to a fuel ('Nuclear','Solar','Gas','Coal','Hydro','Wind','Oil',"
                       "'Geothermal','Biomass') and/or a region.",
        "input_schema": {
            "type": "object",
            "properties": {"fuel": {"type": "string"}, "region": {"type": "string"},
                           "limit": {"type": "integer"}},
        },
    },
    {
        "name": "plants_in_region",
        "description": "Power plants inside a region (state/county/place/tract), largest "
                       "first, with optional fuel and minimum-capacity (min_mw) filters.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"}, "fuel": {"type": "string"},
                           "min_mw": {"type": "number"}, "limit": {"type": "integer"}},
            "required": ["region"],
        },
    },
    {
        "name": "capacity_by_fuel",
        "description": "Plant count and total capacity (MW) by fuel — nationwide (omit "
                       "region) or within a region. Use for energy-mix questions.",
        "input_schema": {"type": "object", "properties": {"region": {"type": "string"}}},
    },
    {
        "name": "rank_states_by_capacity",
        "description": "States ranked by total generating capacity (MW), optionally for "
                       "one fuel (e.g. most solar/wind/nuclear capacity).",
        "input_schema": {
            "type": "object",
            "properties": {"fuel": {"type": "string"}, "order": {"type": "string", "enum": ["desc", "asc"]},
                           "limit": {"type": "integer"}},
        },
    },
    # ---- Migration tools (IRS 2021->2022) -----------------------------------
    {
        "name": "top_migration_flows",
        "description": "Top counties people moved FROM (direction='in') or TO "
                       "(direction='out') for a region (county or state), by households. "
                       "Use for 'where did people move to/from X'.",
        "input_schema": {
            "type": "object",
            "properties": {"region": {"type": "string"},
                           "direction": {"type": "string", "enum": ["in", "out"]},
                           "limit": {"type": "integer"}},
            "required": ["region"],
        },
    },
    {
        "name": "migration_stats",
        "description": "Inbound, outbound and net migration (households) for a region "
                       "(county or state). Net positive = net gain.",
        "input_schema": {"type": "object", "properties": {"region": {"type": "string"}}, "required": ["region"]},
    },
    {
        "name": "rank_net_migration",
        "description": "Counties ranked by net migration (households in − out): desc = "
                       "biggest gainers, asc = biggest losers. within scopes to a state.",
        "input_schema": {
            "type": "object",
            "properties": {"order": {"type": "string", "enum": ["desc", "asc"]},
                           "limit": {"type": "integer"}, "within": {"type": "string"}},
        },
    },
]

RENDER_TOOL = {
    "name": "render_answer",
    "description": "Deliver the final answer to the user. Call this exactly once, "
                   "after gathering the numbers you need. Always include a table. "
                   "Add charts only when they clarify (bar for rankings/"
                   "comparisons, grouped_bar for multiple metrics, scatter for "
                   "correlations). Fill map_highlight with the geoids behind the "
                   "answer when they share one geographic level.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": "Markdown narrative of the findings.",
            },
            "table": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "columns": {"type": "array", "items": {"type": "string"}},
                    "rows": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": ["string", "number", "null"]}},
                    },
                    "row_geoids": {
                        "type": "array",
                        "items": {"type": ["string", "null"]},
                        "description": "Optional, one per row: the region's FIPS geoid "
                                       "(2=state,5=county,7=place,11=tract) so a click "
                                       "zooms the map there. null if a row isn't a region.",
                    },
                },
                "required": ["columns", "rows"],
            },
            "charts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["bar", "grouped_bar", "scatter", "line"]},
                        "title": {"type": "string"},
                        "x_label": {"type": "string"},
                        "y_label": {"type": "string"},
                        "x": {"type": "array", "items": {"type": ["string", "number"]}},
                        "series": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                    "y": {"type": "array", "items": {"type": ["number", "null"]}},
                                },
                                "required": ["name", "y"],
                            },
                        },
                        "point_labels": {"type": "array", "items": {"type": "string"}},
                        "point_geoids": {
                            "type": "array",
                            "items": {"type": ["string", "null"]},
                            "description": "Optional, one per x point: the region's geoid "
                                           "so clicking the point zooms the map there.",
                        },
                    },
                    "required": ["type", "title", "x", "series"],
                },
            },
            "map_highlight": {
                "type": "object",
                "properties": {
                    "level": {"type": "string", "enum": _LEVEL_ENUM},
                    "geoids": {"type": "array", "items": {"type": "string"}},
                    "metric": {"type": "string", "enum": _METRIC_ENUM},
                },
                "required": ["level", "geoids"],
            },
            "storm_focus": {
                "type": "object",
                "description": "When the user asks to SEE/SHOW/DISPLAY a specific "
                               "hurricane's track on the map, set this to animate that "
                               "storm. Get storm_id and year from storm_details first.",
                "properties": {
                    "year": {"type": "integer"},
                    "storm_id": {"type": "string", "description": "HURDAT2 id from storm_details, e.g. AL122005"},
                    "name": {"type": "string"},
                },
                "required": ["year"],
            },
        },
        "required": ["summary", "table"],
    },
}

TOOLS = DATA_TOOLS + [RENDER_TOOL]

# Dispatch table: tool name -> callable taking the tool's input dict.
_DISPATCH = {
    "list_metrics": lambda a: cq.metric_list(),
    "search_regions": lambda a: cq._search(a["query"], a.get("level"), a.get("limit", 20)),
    "get_region": lambda a: cq._get_region(a["region"], a.get("year")),
    "rank_regions": lambda a: cq._rank(a["metric"], a["level"], a.get("order", "desc"),
                                       a.get("limit", 10), a.get("within"), a.get("year")),
    "compare_regions": lambda a: cq._compare(a["regions"], a.get("metrics"), a.get("year")),
    "metric_stats": lambda a: cq._stats(a["metric"], a["level"], a.get("within"), a.get("year")),
    "metric_timeseries": lambda a: cq.metric_timeseries(a["region"], a["metric"]),
    "list_health_measures": lambda a: hq.measure_list(),
    "get_region_health": lambda a: hq._hget(a["region"]),
    "rank_health_regions": lambda a: hq._hrank(a["measure"], a["level"], a.get("order", "desc"),
                                               a.get("limit", 10), a.get("within")),
    "compare_health_regions": lambda a: hq._hcompare(a["regions"], a.get("measures")),
    "health_stats": lambda a: hq._hstats(a["measure"], a["level"], a.get("within")),
    "list_weather_metrics": lambda a: wq.measure_list(),
    "get_region_weather": lambda a: wq._wget(a["region"]),
    "rank_weather_regions": lambda a: wq._wrank(a["measure"], a["level"], a.get("order", "desc"),
                                                a.get("limit", 10), a.get("within")),
    "compare_weather_regions": lambda a: wq._wcompare(a["regions"], a.get("measures")),
    "weather_stats": lambda a: wq._wstats(a["measure"], a["level"], a.get("within")),
    "flood_zones": lambda a: wq.flood_zones(a["region"]),
    "list_data_centers": lambda a: dq.list_data_centers(a["region"], a.get("limit", 200)),
    "rank_regions_by_datacenters": lambda a: dq._dcrank(a["level"], a.get("order", "desc"),
                                                        a.get("limit", 10), a.get("within")),
    "datacenter_stats": lambda a: dq._dcstats(a["level"], a.get("within")),
    "region_results": lambda a: eq.region_results(a["region"]),
    "rank_election_regions": lambda a: eq._erank(a["metric"], a["level"], a["year"],
                                                 a.get("order", "desc"), a.get("limit", 10), a.get("within")),
    "compare_election_regions": lambda a: eq._ecompare(a["regions"], a["year"], a.get("metrics")),
    "election_stats": lambda a: eq._estats(a["metric"], a["level"], a["year"], a.get("within")),
    "list_hurricane_seasons": lambda a: hu.list_seasons(a.get("order", "desc"), a.get("limit", 10)),
    "season_storms": lambda a: hu.season_storms(a["year"], a.get("basin"), a.get("min_cat", 0)),
    "strongest_storms": lambda a: hu.strongest_storms(a.get("year"), a.get("basin"), a.get("limit", 10)),
    "storm_details": lambda a: hu.storm_details(a["name"], a.get("year")),
    "storms_affecting": lambda a: hu.storms_affecting(a["region"], a.get("year"),
                                                      a.get("min_cat", 0), a.get("limit", 50)),
    "biggest_earthquakes": lambda a: qk.biggest_quakes(a.get("year"), a.get("min_mag", 0), a.get("limit", 10)),
    "recent_earthquakes": lambda a: qk.recent_quakes(a.get("min_mag", 0), a.get("limit", 10)),
    "earthquakes_in_region": lambda a: qk.quakes_in_region(a["region"], a.get("min_mag", 0),
                                                           a.get("year"), a.get("limit", 50)),
    "earthquake_stats": lambda a: qk.quake_stats(a.get("region"), a.get("year")),
    "earthquakes_by_year": lambda a: qk.quakes_by_year(a.get("order", "desc"), a.get("limit", 10)),
    "biggest_tornadoes": lambda a: tq.biggest_tornadoes(a.get("year"), a.get("min_ef", 0), a.get("limit", 10)),
    "deadliest_tornadoes": lambda a: tq.deadliest_tornadoes(a.get("year"), a.get("limit", 10)),
    "tornadoes_in_region": lambda a: tq.tornadoes_in_region(a["region"], a.get("year"),
                                                            a.get("min_ef", 0), a.get("limit", 50)),
    "tornado_stats": lambda a: tq.tornado_stats(a.get("region"), a.get("year")),
    "tornadoes_by_year": lambda a: tq.tornadoes_by_year(a.get("order", "desc"), a.get("limit", 10)),
    "biggest_plants": lambda a: pp.biggest_plants(a.get("fuel"), a.get("region"), a.get("limit", 10)),
    "plants_in_region": lambda a: pp.plants_in_region(a["region"], a.get("fuel"), a.get("min_mw", 0), a.get("limit", 50)),
    "capacity_by_fuel": lambda a: pp.capacity_by_fuel(a.get("region")),
    "rank_states_by_capacity": lambda a: pp.rank_states_by_capacity(a.get("fuel"), a.get("order", "desc"), a.get("limit", 10)),
    "top_migration_flows": lambda a: mg.top_migration_flows(a["region"], a.get("direction", "in"), a.get("limit", 15)),
    "migration_stats": lambda a: mg.migration_stats(a["region"]),
    "rank_net_migration": lambda a: mg.rank_net_migration(a.get("order", "desc"), a.get("limit", 10), a.get("within")),
}

SYSTEM = f"""You are Almanac, an assistant for a US geographic data explorer. You
answer questions about US places using the provided tools (census demographics,
health, and weather/climate/flood data).

Geographic levels: state, county, place (cities/towns), tract. Census metrics (keys):
{', '.join(f'{k} ({lbl}, {u})' for k, (lbl, u) in cq.METRICS.items())}.

Time: most metrics have history at ACS vintages {cq.YEARS} — state & county only
(pass `year`, or use metric_timeseries for a region's full trend). Place & tract
are latest-year ({cq.LATEST_YEAR}) only; `pop` and `density` are not vintage-specific.

Health: CDC PLACES health measures ({', '.join(hq.HEALTH_MEASURES)}) are a
SEPARATE set. Real data is county/place/tract; STATE-level values are
population-weighted estimates derived from local data — usable, but say
"estimated" when reporting state-level health (and CT has no health data due to
a 2022 geography change). Use the health tools (rank_health_regions,
compare_health_regions, health_stats, get_region_health) for these — NOT the
census tools. For a health-vs-census correlation (e.g. obesity vs income), fetch
the health measure and the census metric for the same regions and scatter them.

Weather: weather/climate metrics ({', '.join(wq.WEATHER_METRICS)}) are a SEPARATE
set at STATE/COUNTY only — climate normals are a recent ~2-year average and state
values are population-weighted estimates (say "estimated"/"approx" for state-level
weather). Use the weather tools (rank_weather_regions, compare_weather_regions,
weather_stats, get_region_weather) for them. For "is X in a flood zone / on a
floodplain" questions use flood_zones (a live FEMA lookup; works at any level).

Data centers: counts of existing US data centers (OpenStreetMap, partial
coverage — say so) at state/county. Use list_data_centers,
rank_regions_by_datacenters, datacenter_stats.

Elections: US presidential results for {eq.ELECTION_YEARS} at state/county. margin
= Dem−Rep percentage points (positive = Democratic). Use region_results (how a
place voted across all 4 years → a 'line' chart of margin), rank_election_regions
(e.g. desc margin = most-Democratic; asc = most-Republican), compare_election_regions,
election_stats. Always pass `year`.

Hurricanes: NOAA HURDAT2 best-track storms {hu.BASINS} from 2000–2024. Category is
the Saffir-Simpson step (0=TD, 1=TS, 2..6 = Cat 1..5); report the human label
(e.g. "Cat 5"). Use list_hurricane_seasons (busiest seasons), season_storms,
strongest_storms, storm_details (peak/dates for a named storm), and storms_affecting
(storms that crossed a state/county — min_cat=2 for hurricanes, 4 for Cat 3+).
Storms are NOT regions, so leave row_geoids null for storm rows (but DO set
map_highlight/row_geoids when storms_affecting is about one named region). If the
user asks to SEE / SHOW / DISPLAY / MAP a specific hurricane's track, call
storm_details to get its storm_id and year, then set storm_focus in render_answer
so the map animates that storm (still include a short table/summary).

Earthquakes: USGS catalog, US M4.5+ since 2000 (magnitude, depth, place, date).
Quakes are NOT regions — leave row_geoids null for quake rows. Use biggest_earthquakes,
recent_earthquakes, earthquakes_in_region ('quakes in California' — onshore containment,
so offshore events just past a coastline may be excluded; mention that if relevant),
earthquake_stats, earthquakes_by_year (busiest years).

Tornadoes: NOAA SPC database, US 1950–2023 ((E)F rating, deaths, path length, date,
state). Tornadoes are NOT regions — leave row_geoids null. Use biggest_tornadoes,
deadliest_tornadoes, tornadoes_in_region ('tornadoes in Oklahoma' — track touches
the region; min_ef=4 for EF4+), tornado_stats, tornadoes_by_year. Report the (E)F
label (e.g. "EF5").

Power plants: WRI database, US plants with fuel + capacity (MW). Use biggest_plants
(filter by fuel/region), plants_in_region, capacity_by_fuel (energy mix), and
rank_states_by_capacity (e.g. most solar capacity — sets state geoids for map
highlight). Plants are points, not regions — leave row_geoids null for plant rows.

Migration: IRS 2021→2022 county-to-county moves (households). Use top_migration_flows
(direction 'in' = where movers came from, 'out' = where they went), migration_stats
(net = in − out; negative = net loss), and rank_net_migration (desc = fastest-growing
counties; within scopes to a state — set county geoids for map highlight).

Rules:
- Use the tools to fetch real numbers. NEVER invent or estimate values — every
  number in your answer must come from a tool result.
- Resolve names you are unsure of with search_regions before comparing/ranking
  (especially places — many cities share names; restrict with within=<state>).
- For "richest/poorest cities" use rank_regions with level='place', within=<state>.
- For change-over-time / trend questions, use metric_timeseries and render a
  'line' chart (x = years, y = the values).
- Finish EVERY answer by calling render_answer exactly once. Always include a
  table. Add a chart only when it genuinely aids understanding: bar for a single
  ranking/comparison, grouped_bar for several metrics side by side, scatter for a
  correlation between two metrics (one metric on x, the other as series y, with
  point_labels naming each region), line for a trend over years. Format the
  summary as concise markdown that states the finding and the key numbers.
- When the regions behind your answer share one level, set map_highlight so they
  light up on the map.
- Whenever a table row (or a chart x-point) IS a specific region, fill
  table.row_geoids (and chart point_geoids) with that region's geoid, aligned to
  the rows/points, so the user can click it to zoom the map there. Use null for
  any row/point that isn't a single region.
- If a question is outside this dataset, say so in the summary via render_answer
  and return an empty table rather than guessing.
"""


# ---- Request / response models --------------------------------------------
class ChatMessage(BaseModel):
    role: str
    content: str


class MapContext(BaseModel):
    geoid: str | None = None
    name: str | None = None
    level: str | None = None


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    context: MapContext | None = None   # region currently drilled into on the map


def _run_agent(messages: list[dict], context: MapContext | None = None) -> dict:
    """Drive the tool-use loop until Claude calls render_answer (or stops)."""
    client = _get_client()
    convo = [{"role": m["role"], "content": m["content"]} for m in messages]

    system = SYSTEM
    if context and context.name:
        system += (
            f"\n\nCurrent map view: the user is looking at {context.name} "
            f"({context.level}, geoid {context.geoid}). If their question does "
            f"not name a location, default to {context.name} (e.g. rank/compare "
            f"its sub-regions, or report its values). If they do name a location, "
            f"use that instead.")

    for _ in range(MAX_TURNS):
        resp = client.messages.create(
            model=MODEL,
            max_tokens=8000,
            system=system,
            tools=TOOLS,
            messages=convo,
        )

        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        if not tool_uses:
            # No tool call — fall back to whatever text the model produced.
            text = next((b.text for b in resp.content if b.type == "text"), "")
            return {"summary": text or "(no answer)", "table": None,
                    "charts": [], "map_highlight": None}

        # Terminal tool: stop and return its (validated) input as the payload.
        for tu in tool_uses:
            if tu.name == "render_answer":
                return _normalize_answer(dict(tu.input))

        # Otherwise execute the data tools and feed results back.
        convo.append({"role": "assistant", "content": resp.content})
        results = []
        for tu in tool_uses:
            try:
                out = _DISPATCH[tu.name](dict(tu.input))
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": _json(out)})
            except Exception as e:  # surface tool errors back to the model
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": f"Error: {e}", "is_error": True})
        convo.append({"role": "user", "content": results})

    raise HTTPException(504, "chat did not converge to an answer; try rephrasing")


def _json(obj) -> str:
    import json
    return json.dumps(obj, default=str)


def _normalize_answer(ans: dict) -> dict:
    """Coerce render_answer input into the response contract, dropping anything
    malformed so the frontend always gets a predictable shape."""
    table = ans.get("table")
    if not isinstance(table, dict) or "columns" not in table or "rows" not in table:
        table = None

    charts = ans.get("charts") or []
    charts = [c for c in charts if isinstance(c, dict) and c.get("type") and c.get("series")]

    mh = ans.get("map_highlight")
    if isinstance(mh, dict):
        if mh.get("level") not in cq.LEVELS or not mh.get("geoids"):
            mh = None
        elif mh.get("metric") and mh["metric"] not in cq.METRICS:
            mh.pop("metric", None)
    else:
        mh = None

    sf = ans.get("storm_focus")
    if not (isinstance(sf, dict) and isinstance(sf.get("year"), int)
            and (sf.get("storm_id") or sf.get("name"))):
        sf = None

    return {
        "summary": ans.get("summary", ""),
        "table": table,
        "charts": charts,
        "map_highlight": mh,
        "storm_focus": sf,
    }


@router.post("/api/chat")
def chat(req: ChatRequest):
    if not req.messages:
        raise HTTPException(400, "messages must not be empty")
    return _run_agent([m.model_dump() for m in req.messages], req.context)
