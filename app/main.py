"""
Spec B — FastAPI backend serving GeoJSON from PostGIS.

Endpoints (all return a GeoJSON FeatureCollection; each feature's properties
carry geoid, name, pop):
    GET /api/states                       all states (currently just VA)
    GET /api/counties                     all county-equivalents in the state
    GET /api/tracts?county=<5-digit FIPS> tracts within one county
    GET /api/tracts                       all tracts (heavy: ~2,186 features)

GeoJSON is assembled inside PostgreSQL with ST_AsGeoJSON + jsonb aggregation,
so the database does the geometry serialization.

Run:  uv run uvicorn app.main:app --reload
"""

import os
import pathlib

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, text


def _load_dotenv():
    env = pathlib.Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://geo:geo@localhost:5432/geo"
)
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

app = FastAPI(title="Almanac — US data explorer")

# Build a GeoJSON FeatureCollection from a table, optionally filtered by a
# county prefix (tracts whose 11-digit geoid starts with the 5-digit county).
# Census metrics come from the geo table (aliased g); CDC PLACES health measures
# are LEFT JOINed from the `health` table by geoid (geoid lengths are distinct
# per level, so geoid alone is a safe key). States have no health row -> nulls.
FC_SQL = """
SELECT jsonb_build_object(
  'type', 'FeatureCollection',
  'features', COALESCE(jsonb_agg(feature), '[]'::jsonb)
)
FROM (
  SELECT jsonb_build_object(
    'type', 'Feature',
    'geometry', ST_AsGeoJSON(g.geom)::jsonb,
    -- jsonb_build_object caps at 50 keys, so merge per-source chunks with ||.
    'properties', (
      jsonb_build_object(
        'geoid', g.geoid, 'name', g.name, 'pop', pop, 'density', density,
        'pop_acs', pop_acs, 'income', income,
        'median_age', median_age, 'pct_bachelors', pct_bachelors,
        'home_value', home_value, 'rent', rent, 'poverty_rate', poverty_rate,
        'homeownership', homeownership, 'unemployment', unemployment,
        'pct_foreign_born', pct_foreign_born, 'uninsured_rate', uninsured_rate,
        'mean_commute', mean_commute, 'pct_work_from_home', pct_work_from_home,
        'rent_burden', rent_burden, 'pct_broadband', pct_broadband,
        'pct_hispanic', pct_hispanic, 'pct_white', pct_white,
        'pct_black', pct_black, 'pct_asian', pct_asian, 'gini', gini)
      || jsonb_build_object(
        'obesity', h.obesity, 'diabetes', h.diabetes, 'bphigh', h.bphigh,
        'smoking', h.smoking, 'no_activity', h.no_activity,
        'mental_distress', h.mental_distress, 'poor_health', h.poor_health,
        'asthma', h.asthma, 'copd', h.copd, 'uninsured_adults', h.uninsured_adults,
        'checkup', h.checkup, 'disability', h.disability)
      || jsonb_build_object(
        'temp_avg', wx.temp_avg, 'precip_annual', wx.precip_annual,
        'snow_annual', wx.snow_annual, 'riverine_flood_risk', wx.riverine_flood_risk,
        'coastal_flood_risk', wx.coastal_flood_risk, 'hurricane_risk', wx.hurricane_risk,
        'tornado_risk', wx.tornado_risk, 'heat_wave_risk', wx.heat_wave_risk,
        'wildfire_risk', wx.wildfire_risk, 'winter_weather_risk', wx.winter_weather_risk,
        'dc_count', dc.dc_count,
        'margin', el.margin, 'pct_dem', el.pct_dem, 'pct_gop', el.pct_gop,
        'winner', el.winner, 'total_votes', el.total_votes))
  ) AS feature
  FROM {table} g
  LEFT JOIN health h ON h.geoid = g.geoid
  LEFT JOIN weather wx ON wx.geoid = g.geoid
  LEFT JOIN dc_counts dc ON dc.geoid = g.geoid
  LEFT JOIN elections el ON el.geoid = g.geoid AND el.year = 2024
  {where}
  ORDER BY g.geoid
) t;
"""


def feature_collection(table: str, prefix: str | None = None) -> dict:
    """GeoJSON for a table, optionally filtered to geoids starting with prefix
    (a 2-digit state FIPS for counties, or 5-digit county FIPS for tracts)."""
    where = ""
    params = {}
    if prefix is not None:
        where = "WHERE g.geoid LIKE :prefix"
        params["prefix"] = f"{prefix}%"
    sql = FC_SQL.format(table=table, where=where)
    with engine.connect() as conn:
        row = conn.execute(text(sql), params).scalar_one()
    return row


@app.get("/api/states")
def states():
    return JSONResponse(feature_collection("states"))


@app.get("/api/counties")
def counties(state: str | None = Query(default=None, description="2-digit state FIPS")):
    if state is not None and (len(state) != 2 or not state.isdigit()):
        raise HTTPException(400, "state must be a 2-digit FIPS code, e.g. 51")
    return JSONResponse(feature_collection("counties", state))


@app.get("/api/tracts")
def tracts(county: str | None = Query(default=None, description="5-digit county FIPS")):
    if county is not None and (len(county) != 5 or not county.isdigit()):
        raise HTTPException(400, "county must be a 5-digit FIPS code, e.g. 51059")
    if county is None:
        raise HTTPException(400, "county is required (national tract load is too large)")
    return JSONResponse(feature_collection("tracts", county))


@app.get("/api/places")
def places(state: str | None = Query(default=None, description="2-digit state FIPS")):
    if state is None or len(state) != 2 or not state.isdigit():
        raise HTTPException(400, "state is required (2-digit FIPS, e.g. 51); national place load is too large")
    return JSONResponse(feature_collection("places", state))


@app.get("/api/metrics")
def metrics(
    level: str = Query(description="state | county"),
    year: int = Query(description="ACS vintage: 2013, 2018, or 2023"),
    state: str | None = Query(default=None, description="optional 2-digit state FIPS to scope counties"),
):
    """Metric values (no geometry) for a past vintage, so the map can recolor a
    year without refetching boundaries. Reads metrics_history (state/county)."""
    from census_query import HIST_LEVELS, YEARS, HIST_COLS
    if level not in HIST_LEVELS:
        raise HTTPException(400, f"level must be one of {sorted(HIST_LEVELS)}")
    if year not in YEARS:
        raise HTTPException(400, f"year must be one of {YEARS}")
    cols = ", ".join(HIST_COLS)
    sql = f"SELECT geoid, {cols} FROM metrics_history WHERE level = :lvl AND year = :yr"
    params: dict = {"lvl": level, "yr": year}
    if state is not None:
        sql += " AND geoid LIKE :p"
        params["p"] = f"{state}%"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    out = {r["geoid"]: {c: r[c] for c in HIST_COLS} for r in rows}
    return JSONResponse({"level": level, "year": year, "metrics": out})


@app.get("/api/flood")
def flood(bbox: str = Query(description="minLon,minLat,maxLon,maxLat (WGS84)")):
    """Proxy FEMA's National Flood Hazard Layer — flood-zone polygons within a
    viewport bbox, as GeoJSON, for the map's flood overlay (avoids CORS; bounded)."""
    import requests
    parts = bbox.split(",")
    if len(parts) != 4 or not all(_isfloat(p) for p in parts):
        raise HTTPException(400, "bbox must be minLon,minLat,maxLon,maxLat")
    try:
        r = requests.get(
            "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query",
            params={
                "geometry": bbox, "geometryType": "esriGeometryEnvelope", "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects", "outFields": "FLD_ZONE",
                "returnGeometry": "true", "outSR": 4326,
                # Simplify geometry — without this the raw polygons are too large
                # for FEMA's server to serialize (500) and too heavy for the map.
                "maxAllowableOffset": 0.0005,
                "f": "geojson",
            }, headers={"User-Agent": "almanac/1.0"}, timeout=40)
        r.raise_for_status()
        return JSONResponse(r.json())
    except requests.RequestException as e:
        raise HTTPException(502, f"FEMA NFHL unavailable: {e}")


def _isfloat(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


@app.get("/api/datacenters")
def datacenters():
    """All OSM data-center facilities as a GeoJSON point FeatureCollection
    (only ~1.6k, so served whole) for the map overlay."""
    sql = """
    SELECT jsonb_build_object(
      'type', 'FeatureCollection',
      'features', COALESCE(jsonb_agg(jsonb_build_object(
        'type', 'Feature',
        'geometry', jsonb_build_object('type', 'Point', 'coordinates', jsonb_build_array(lon, lat)),
        'properties', jsonb_build_object('name', name, 'operator', operator)
      )), '[]'::jsonb))
    FROM data_centers WHERE lat IS NOT NULL AND lon IS NOT NULL;
    """
    with engine.connect() as conn:
        return JSONResponse(conn.execute(text(sql)).scalar_one())


@app.get("/api/hurricane_years")
def hurricane_years():
    """Distinct hurricane seasons available, newest first, for the season picker."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT DISTINCT year FROM hurricanes ORDER BY year DESC")).all()
    return JSONResponse([r[0] for r in rows])


@app.get("/api/hurricanes")
def hurricanes(year: int = Query(description="hurricane season, e.g. 2005")):
    """All storms in one season as tracks for the animated map overlay. Each
    storm carries its full best-track (points = [lon, lat, t_hours, wind, cat]);
    t_min/t_max bound the season clock so the frontend can sweep time."""
    sql = text("""
        SELECT jsonb_build_object(
          'year', :yr,
          'storms', COALESCE(jsonb_agg(jsonb_build_object(
            'storm_id', storm_id, 'name', name, 'basin', basin,
            'max_wind', max_wind, 'max_cat', max_cat, 'track', track)
            ORDER BY max_cat DESC), '[]'::jsonb),
          't_min', MIN((track->0->>2)::float),
          't_max', MAX((track->-1->>2)::float)
        )
        FROM hurricanes WHERE year = :yr""")
    with engine.connect() as conn:
        return JSONResponse(conn.execute(sql, {"yr": year}).scalar_one())


@app.get("/api/powerplants")
def powerplants(minmw: float = Query(default=0, description="minimum capacity (MW)")):
    """US power plants as a GeoJSON point FeatureCollection (name, fuel, capacity
    MW) for the map overlay. Ordered by capacity so the biggest draw on top."""
    sql = text("""
        SELECT jsonb_build_object(
          'type', 'FeatureCollection',
          'features', COALESCE(jsonb_agg(jsonb_build_object(
            'type', 'Feature',
            'geometry', jsonb_build_object('type', 'Point', 'coordinates', jsonb_build_array(lon, lat)),
            'properties', jsonb_build_object('name', name, 'fuel', fuel, 'mw', capacity_mw)
          ) ORDER BY capacity_mw NULLS FIRST), '[]'::jsonb))
        FROM power_plants WHERE capacity_mw >= :m""")
    with engine.connect() as conn:
        return JSONResponse(conn.execute(sql, {"m": minmw}).scalar_one())


@app.get("/api/tornado_years")
def tornado_years():
    """Distinct tornado years available, newest first."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT DISTINCT yr FROM tornadoes ORDER BY yr DESC")).all()
    return JSONResponse([r[0] for r in rows])


@app.get("/api/tornadoes")
def tornadoes(year: int = Query(description="tornado year, e.g. 2011")):
    """All tornadoes in a year as start→end tracks (m = (E)F scale, t = hours since
    Jan 1) for the animated map overlay; t_min/t_max bound the season clock."""
    sql = text("""
        SELECT jsonb_build_object(
          'year', :yr, 't_min', MIN(t_hours), 't_max', MAX(t_hours),
          'tors', COALESCE(jsonb_agg(jsonb_build_object(
            'm', mag, 'fat', fat, 'inj', inj, 'len', len_mi, 'st', st,
            'date', to_char(date, 'YYYY-MM-DD'), 't', t_hours,
            'path', CASE WHEN elat <> 0 OR elon <> 0
              THEN jsonb_build_array(jsonb_build_array(slon, slat), jsonb_build_array(elon, elat))
              ELSE jsonb_build_array(jsonb_build_array(slon, slat)) END)
            ORDER BY mag NULLS FIRST), '[]'::jsonb))
        FROM tornadoes WHERE yr = :yr""")
    with engine.connect() as conn:
        return JSONResponse(conn.execute(sql, {"yr": year}).scalar_one())


@app.get("/api/dem/{z}/{x}/{y}.png")
def dem(z: int, x: int, y: int):
    """Proxy AWS terrarium DEM tiles (global, terrarium-encoded) through our own
    origin. The 3D-terrain feature needs to read DEM pixels into a WebGL texture,
    which requires CORS; the AWS S3 bucket sends none, so we re-serve same-origin."""
    import requests
    url = f"https://elevation-tiles-prod.s3.amazonaws.com/terrarium/{z}/{x}/{y}.png"
    try:
        r = requests.get(url, headers={"User-Agent": "almanac/1.0"}, timeout=20)
    except requests.RequestException as e:
        raise HTTPException(502, f"DEM tile unavailable: {e}")
    return Response(content=r.content, media_type="image/png",
                    status_code=r.status_code, headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/earthquakes")
def earthquakes(minmag: float = Query(default=4.5, description="minimum magnitude")):
    """US earthquakes (USGS, M4.5+ since 2000) as a GeoJSON point FeatureCollection
    for the map overlay. Ordered weakest-first so the biggest quakes draw on top.
    Each feature carries mag, depth (km), place, and t (epoch ms)."""
    sql = text("""
        SELECT jsonb_build_object(
          'type', 'FeatureCollection',
          'features', COALESCE(jsonb_agg(jsonb_build_object(
            'type', 'Feature',
            'geometry', jsonb_build_object('type', 'Point', 'coordinates', jsonb_build_array(lon, lat)),
            'properties', jsonb_build_object('mag', mag, 'depth', depth_km, 'place', place,
                                             't', extract(epoch from time) * 1000)
          ) ORDER BY mag), '[]'::jsonb))
        FROM earthquakes WHERE mag >= :m""")
    with engine.connect() as conn:
        return JSONResponse(conn.execute(sql, {"m": minmag}).scalar_one())


@app.get("/api/commutes")
def commutes(
    geoid: str = Query(description="5-digit county FIPS"),
    dir: str = Query(default="out", description="out = where residents work; in = where workers live"),
    limit: int = Query(default=12, description="top N flows by worker count"),
):
    """Top county-to-county commuting flows for one county, as arcs with endpoint
    centroids. dir='out': arcs from this county to where its residents commute;
    dir='in': arcs from where workers live into this county. Excludes the large
    work-in-home-county self-flow."""
    if len(geoid) != 5 or not geoid.isdigit():
        raise HTTPException(400, "geoid must be a 5-digit county FIPS")
    if dir not in ("out", "in"):
        raise HTTPException(400, "dir must be 'out' or 'in'")
    sel_col, oth_col = ("res_geoid", "wp_geoid") if dir == "out" else ("wp_geoid", "res_geoid")
    # source/target so the arc always points in the direction of travel
    # (residence -> workplace): out = sel->other, in = other->sel.
    src, tgt = ("sel", "oth") if dir == "out" else ("oth", "sel")
    sql = text(f"""
        SELECT f.{oth_col} AS other, oth.name AS name, f.workers,
               ST_X(ST_PointOnSurface({src}.geom)) AS fx, ST_Y(ST_PointOnSurface({src}.geom)) AS fy,
               ST_X(ST_PointOnSurface({tgt}.geom)) AS tx, ST_Y(ST_PointOnSurface({tgt}.geom)) AS ty
        FROM commute_flows f
        JOIN counties sel ON sel.geoid = f.{sel_col}
        JOIN counties oth ON oth.geoid = f.{oth_col}
        WHERE f.{sel_col} = :g AND f.{oth_col} <> :g
        ORDER BY f.workers DESC LIMIT :n""")
    with engine.connect() as conn:
        name = conn.execute(text("SELECT name FROM counties WHERE geoid = :g"), {"g": geoid}).scalar()
        if name is None:
            raise HTTPException(404, f"no county with geoid {geoid}")
        rows = conn.execute(sql, {"g": geoid, "n": limit}).mappings().all()
    arcs = [{"other": r["other"], "name": r["name"], "workers": r["workers"],
             "from": [r["fx"], r["fy"]], "to": [r["tx"], r["ty"]]} for r in rows]
    return JSONResponse({"geoid": geoid, "name": name, "dir": dir, "arcs": arcs})


@app.get("/api/migration")
def migration(
    geoid: str = Query(description="5-digit county FIPS"),
    dir: str = Query(default="in", description="in = where new residents came from; out = where movers went"),
    limit: int = Query(default=12, description="top N flows by households"),
):
    """Top county-to-county migration flows for one county (IRS 2021→2022), as arcs
    with endpoint centroids. Arrows point in the direction of the move (origin →
    destination): dir='in' = others → this county; dir='out' = this county → others."""
    if len(geoid) != 5 or not geoid.isdigit():
        raise HTTPException(400, "geoid must be a 5-digit county FIPS")
    if dir not in ("in", "out"):
        raise HTTPException(400, "dir must be 'in' or 'out'")
    sel_col, oth_col = ("dest_geoid", "orig_geoid") if dir == "in" else ("orig_geoid", "dest_geoid")
    src, tgt = ("oth", "sel") if dir == "in" else ("sel", "oth")   # arc = origin -> destination
    sql = text(f"""
        SELECT f.{oth_col} AS other, oth.name AS name, f.households AS n,
               ST_X(ST_PointOnSurface({src}.geom)) AS fx, ST_Y(ST_PointOnSurface({src}.geom)) AS fy,
               ST_X(ST_PointOnSurface({tgt}.geom)) AS tx, ST_Y(ST_PointOnSurface({tgt}.geom)) AS ty
        FROM migration_flows f
        JOIN counties sel ON sel.geoid = f.{sel_col}
        JOIN counties oth ON oth.geoid = f.{oth_col}
        WHERE f.{sel_col} = :g
        ORDER BY f.households DESC LIMIT :n""")
    with engine.connect() as conn:
        name = conn.execute(text("SELECT name FROM counties WHERE geoid = :g"), {"g": geoid}).scalar()
        if name is None:
            raise HTTPException(404, f"no county with geoid {geoid}")
        rows = conn.execute(sql, {"g": geoid, "n": limit}).mappings().all()
    arcs = [{"other": r["other"], "name": r["name"], "n": r["n"],
             "from": [r["fx"], r["fy"]], "to": [r["tx"], r["ty"]]} for r in rows]
    return JSONResponse({"geoid": geoid, "name": name, "dir": dir, "arcs": arcs})


@app.get("/api/election")
def election(
    level: str = Query(description="state | county"),
    year: int = Query(description="2012, 2016, 2020, or 2024"),
    state: str | None = Query(default=None, description="optional 2-digit state FIPS"),
):
    """Election metric values (no geometry) for a year, merged client-side onto
    the map. margin = Dem−Rep percentage points."""
    from election_query import EL_LEVELS, ELECTION_YEARS
    if level not in EL_LEVELS:
        raise HTTPException(400, f"level must be one of {sorted(EL_LEVELS)}")
    if year not in ELECTION_YEARS:
        raise HTTPException(400, f"year must be one of {ELECTION_YEARS}")
    cols = ["margin", "pct_dem", "pct_gop", "total_votes", "winner"]
    sql = (f"SELECT geoid, {', '.join(cols)} FROM elections "
           f"WHERE level = :lvl AND year = :yr")
    params: dict = {"lvl": level, "yr": year}
    if state is not None:
        sql += " AND geoid LIKE :p"
        params["p"] = f"{state}%"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    out = {r["geoid"]: {c: r[c] for c in cols} for r in rows}
    return JSONResponse({"level": level, "year": year, "metrics": out})


# Conversational census Q&A (POST /api/chat). Imported here — after
# _load_dotenv() — so census_query resolves DATABASE_URL from .env. Must be
# registered before the catch-all static mount below so /api/* resolves first.
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app import chat  # noqa: E402

app.include_router(chat.router)

# Serve the static frontend (Spec C) from /, if present.
_web = pathlib.Path(__file__).resolve().parent.parent / "web"
if _web.exists():
    app.mount("/", StaticFiles(directory=str(_web), html=True), name="web")
