# Geospatial — USA Population Drill-Down Map

## Goal
A **learning project**: an interactive map where you click to drill down
**state → county → tract**, seeing each region shaded by population (choropleth)
and the exact 2020 resident count on click. First slice is **Virginia**, built
end-to-end, then scaled out. The map is the vehicle; the point is hands-on
experience across the full geospatial stack.

## Learning goals
- Frontend mapping (interactive choropleth, click/drill-down UX)
- Geospatial data (TIGER boundaries, GeoJSON, projections, joining geometry to data)
- Census data wrangling (pulling/cleaning Census Bureau data)
- Full-stack plumbing (spatial DB + API serving data to the map)

## Locked decisions
| # | Decision | Choice |
|---|----------|--------|
| 1 | Purpose | Learning exercise (clarity > polish) |
| 2 | Drill-down levels | State → County → **Tract** (clean FIPS nesting) |
| 3 | Scope | **All 50 states + DC** (built VA-first, then scaled). Excludes territories. |
| 4 | Display | Choropleth shading **+** click-to-see exact number |
| 5 | Population data | **2020 Decennial** P.L. 94-171 / P1 (true headcount) |
| 6 | Geometry | TIGER/Line 2020 boundaries, simplified for web |
| 7 | Storage | **PostGIS** (Docker) |
| 8 | Backend | **Python + FastAPI**, queries PostGIS, serves GeoJSON |
| 9 | Frontend | **MapLibre GL JS** (choropleth fill + click popup) |
| 10 | Deployment | Local now (localhost), built clean enough to deploy later |

## Notes / gotchas
- Virginia has **independent cities** that aren't in any county, but the Census
  assigns them FIPS county codes (county-equivalents), so state→county→tract
  nesting still holds. VA ≈ 133 county-equivalents, ≈ 2,000 tracts.

## Compartmentalized specs
Each is buildable and testable on its own.

### Spec A — Data ingestion ✅ DONE
`scripts/ingest.py` downloads 2020 cartographic boundaries + Decennial P1
population, joins by GEOID, loads `states`/`counties`/`tracts` into PostGIS.
Verified: US total 331,449,281 (exact). 51 states, 3,143 counties, 84,122 tracts.

### Spec B — Backend API ✅ DONE
`app/main.py`: `/api/states`, `/api/counties?state=<2-digit>`,
`/api/tracts?county=<5-digit>`. GeoJSON assembled in PostgreSQL
(ST_AsGeoJSON + jsonb). Population in each feature's properties.

### Spec C — Map frontend ✅ DONE
`web/index.html` (MapLibre): quantile choropleth, legend, hover readout of
exact count, click popup. Served as static files by FastAPI.

### Spec D — Drill-down interaction ✅ DONE
Click state → counties → tracts; breadcrumb navigation back up; fixed national
view, fit-to-bounds at deeper levels.

### Spec E — Scale to all 50 states + DC ✅ DONE

### Spec G — ACS metrics + metric switcher ✅ DONE
Ingest adds ACS 5-year (2019-2023) columns to every table: median household
income, median age, % bachelor's+, and ACS population estimate. ACS N/A codes
(large negatives) cleaned to NULL. Frontend "Color by" dropdown re-styles the
choropleth/legend/insets live; info panel lists all metrics; grey = no data.

### Spec H — Alaska/Hawaii inset mini-maps ✅ DONE
Two small MapLibre maps (bottom-left) render AK and HI from the national states
data, share the active metric, update the readout on hover, and drill into the
state on click. Visible only at the national view.

### Spec I — Census MCP server ✅ DONE
`mcp_server/server.py` (FastMCP, stdio) exposes the cleaned PostGIS dataset as
agent tools: list_metrics, search_regions, get_region, rank_regions,
compare_regions, metric_stats. Name resolution prefers the coarsest geography
on cross-level ties ('Mississippi' -> state). Registered for Claude Code via
`.mcp.json`. Complements (does not replace) the map's REST/GeoJSON API.

### Spec F — Deploy to the web (not started)
Containerize the app + host Postgres; build is already config-driven
(DATABASE_URL, CENSUS_API_KEY via env).
