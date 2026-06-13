# Almanac — US data explorer

Click a US map to drill down **state → county → city/place → census tract**,
shaded by any of dozens of metrics across **census** demographics, **health**
(CDC PLACES), and **weather/climate/flood** — with a year selector for census
time-series, a live FEMA flood-zone overlay, and **Almanac**, an AI chat
assistant that answers questions and draws tables/charts. Built on PostGIS,
geopandas, a FastAPI GeoJSON API, a MapLibre frontend, and three MCP servers.
See [SPEC.md](SPEC.md) for the original design.

> Started as a census population drill-down (hence the `census-*` module names);
> grown into a multi-source US data explorer.

## Stack
- **PostGIS** (Docker) — spatial database
- **Python / geopandas** — downloads & loads Census data (`scripts/ingest.py`)
- **FastAPI** — serves GeoJSON from PostGIS (`app/main.py`)
- **MapLibre GL JS** — interactive choropleth (`web/index.html`)

## One-time setup
1. Get a free Census API key: https://api.census.gov/data/key_signup.html
   (activate it via the email link), then:
   ```bash
   cp .env.example .env        # put your key in CENSUS_API_KEY
   ```
2. Install deps: `uv sync`

## Run
```bash
docker compose up -d                  # start PostGIS
uv run python scripts/ingest.py       # download + load all 50 states + DC (~minutes)
uv run uvicorn app.main:app --port 8000
open http://localhost:8000/
```

## Data
2020 Decennial Census P.L. 94-171 (P1 total population) + ACS 5-year 2019-2023
(median household income, median age, % bachelor's+, ACS population estimate),
joined to 2020 cartographic boundary files (500k, web-simplified). 50 states +
DC; territories excluded. Verified US total = 331,449,281.

## Features
- Drill down state → county → tract; choropleth + hover readout + click popup
- **"Color by"** switcher: population, income, median age, % bachelor's+, ACS pop
- **Alaska/Hawaii insets** (bottom-left) at the national view, share the metric

## API
- `GET /api/states` — all states
- `GET /api/counties?state=<2-digit FIPS>` — counties in a state
- `GET /api/tracts?county=<5-digit FIPS>` — tracts in a county

Each returns a GeoJSON FeatureCollection; properties carry `geoid`, `name`, and
all 13 metrics.

## MCP server (optional)
`mcp_server/server.py` exposes the cleaned dataset to agents (e.g. Claude Code)
as tools — ask things like "top 10 highest-poverty counties in Texas" without
knowing Census variable codes. Tools: `list_metrics`, `search_regions`,
`get_region`, `rank_regions`, `compare_regions`, `metric_stats`.

Registered via `.mcp.json`; needs PostGIS running. Run standalone with:
```bash
uv run python mcp_server/server.py    # stdio
```

## Health data — CDC PLACES (separate source + MCP server)
`scripts/ingest_health.py` loads a curated 12 CDC PLACES 2025 health measures
(obesity, diabetes, high blood pressure, smoking, mental distress, …) into a
`health` table at **county / place / tract** (CDC PLACES has no state-level
data). They join onto the census geographies by geoid, so they appear on the map
("Color by" → Health) and in the "Ask Census" chat alongside census metrics.

A **separate** MCP server `mcp_server/health_server.py` (`census-health`, also in
`.mcp.json`) exposes them via `list_health_measures`, `get_region_health`,
`rank_health_regions`, `compare_health_regions`, `health_stats`. Query logic is
in `health_query.py` (reuses `census_query`'s DB + name resolution).
```bash
uv run python scripts/ingest_health.py   # load the health table
uv run python mcp_server/health_server.py # stdio
```

## Weather data — climate + FEMA risk + flood zones (separate source + MCP server)
`scripts/ingest_weather.py` builds a `weather` table at **state / county** from
two sources: **Open-Meteo** climate normals (avg temperature, precipitation,
snowfall, computed at county centroids) and the **FEMA National Risk Index**
(riverine/coastal flood, hurricane, tornado, heat-wave, wildfire, winter-weather
risk scores). State values are population-weighted estimates. These appear on the
map ("Color by" → Weather) and in chat.

Actual **flood-hazard zones** are not ingested — they're queried live from FEMA's
National Flood Hazard Layer: a **"🌊 Flood zones"** map toggle (overlays the
floodplain polygons when zoomed in, via `GET /api/flood`) and a `flood_zones`
chat/MCP tool ("is X in a flood zone?").

A **separate** MCP server `mcp_server/weather_server.py` (`census-weather`, in
`.mcp.json`) exposes `list_weather_metrics`, `get_region_weather`,
`rank_weather_regions`, `compare_weather_regions`, `weather_stats`, `flood_zones`.
Query logic is in `weather_query.py`.
```bash
uv run python scripts/ingest_weather.py    # load the weather table (throttled; minutes)
uv run python mcp_server/weather_server.py # stdio
```
