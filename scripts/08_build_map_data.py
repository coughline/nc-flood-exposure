"""Build the web map's data files in docs/layers from the pipeline's results.

Everything stays in WGS84, as the sources deliver it, which is what web maps
use. The counting rules are imported, so the map always matches the counts.
"""
import argparse
import gzip
import importlib
import json
import math
from pathlib import Path

import duckdb
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

counting = importlib.import_module("04_count_exposure")
OUT = Path("docs/layers")
CRS = "EPSG:2264"  # NC State Plane, US survey feet
WORLD = math.pi * 6378137  # half the width of the web map projection, meters

# Strictest tier first: each building is drawn once, in the first that applies.
TIERS = ["floodway", "pct1", "pct02", "future"]
ZONES = {
    "floodway": "in_1pct_zone AND zone_subtype = 'FLOODWAY'",
    "pct1": "in_1pct_zone AND zone_subtype IS DISTINCT FROM 'FLOODWAY'",
    "pct02": "zone = '0.2 PCT ANNUAL CHANCE FLOOD HAZARD'",
    "future": "zone = 'X' AND zone_subtype = '1 PCT FUTURE CONDITIONS'",
}


def write_tiles(con, table: str, name: str, low: int, high: int) -> None:
    """Cut a table into vector tiles and pack them into one PMTiles file.

    Each zoom level is cut from the pieces of the level above, so a county-long
    stream polygon is not compared with every small tile.
    """
    con.execute(f"""
        CREATE OR REPLACE TABLE pieces AS
        SELECT * EXCLUDE (geom), NULL::BIGINT AS x, NULL::BIGINT AS y,
               ST_Transform(geom, 'EPSG:4326', 'EPSG:3857') AS geom FROM {table}
    """)
    fields = ", ".join(f"'{row[0]}': {row[0]}" for row in con.execute(
        "DESCRIBE pieces").fetchall() if row[0] not in ("x", "y"))
    path = OUT / f"{name}.pmtiles"
    partial = path.with_suffix(".partial")
    with open(partial, "wb") as f:
        writer = Writer(f)
        for zoom in range(low, high + 1):  # PMTiles wants tiles in this order
            size = 2 * WORLD / 2**zoom
            edge = size / 64  # overlap between tiles, so edges don't show
            con.execute(f"""
                CREATE OR REPLACE TABLE pieces AS
                WITH wide AS (
                    SELECT * EXCLUDE (x, y), x AS parent_x, y AS parent_y,
                           unnest(range(
                        floor((ST_XMin(geom) + {WORLD}) / {size})::BIGINT,
                        floor((ST_XMax(geom) + {WORLD}) / {size})::BIGINT + 1)) AS x
                    FROM pieces
                ), placed AS (
                    SELECT *, unnest(range(
                        floor(({WORLD} - ST_YMax(geom)) / {size})::BIGINT,
                        floor(({WORLD} - ST_YMin(geom)) / {size})::BIGINT + 1)) AS y
                    FROM wide WHERE parent_x IS NULL OR parent_x = x // 2
                )
                SELECT * EXCLUDE (parent_x, parent_y) REPLACE (
                    ST_Intersection(geom, ST_MakeEnvelope(
                        x * {size} - {WORLD} - {edge},
                        {WORLD} - (y + 1) * {size} - {edge},
                        (x + 1) * {size} - {WORLD} + {edge},
                        {WORLD} - y * {size} + {edge})) AS geom)
                FROM placed WHERE parent_y IS NULL OR parent_y = y // 2
            """)
            # Stored as a table so each shape is simplified only once.
            con.execute(f"""
                CREATE OR REPLACE TABLE drawn AS
                    SELECT * REPLACE (ST_AsMVTGeom(
                        ST_SimplifyPreserveTopology(geom, {size / 8192}),
                        ST_Extent(ST_TileEnvelope({zoom}, x::INTEGER, y::INTEGER)),
                        4096, 64, true) AS geom)
                    FROM pieces WHERE NOT ST_IsEmpty(geom)
            """)
            tiles = con.execute(f"""
                SELECT x, y, ST_AsMVT({{{fields}}}, '{name}', 4096, 'geom')
                FROM drawn WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
                GROUP BY x, y
            """).fetchall()
            for tile_id, data in sorted((zxy_to_tileid(zoom, x, y), d)
                                        for x, y, d in tiles):
                writer.write_tile(tile_id, gzip.compress(data))
        west, south, east, north = con.execute(
            f"SELECT min(ST_XMin(geom)), min(ST_YMin(geom)), max(ST_XMax(geom)), "
            f"max(ST_YMax(geom)) FROM {table}").fetchone()
        writer.finalize({
            "tile_type": TileType.MVT, "tile_compression": Compression.GZIP,
            "min_zoom": low, "max_zoom": high, "center_zoom": low,
            "min_lon_e7": int(west * 1e7), "min_lat_e7": int(south * 1e7),
            "max_lon_e7": int(east * 1e7), "max_lat_e7": int(north * 1e7),
            "center_lon_e7": int((west + east) / 2 * 1e7),
            "center_lat_e7": int((south + north) / 2 * 1e7),
        }, {"vector_layers": [{"id": name, "minzoom": low, "maxzoom": high,
                               "fields": {}}]})
    partial.replace(path)
    print(f"{path}: {path.stat().st_size / 1e6:.1f} MB", flush=True)


def write_geojson(con, query: str, name: str) -> None:
    """Write rows of (GeoJSON geometry, properties) as a feature collection."""
    features = [{"type": "Feature", "geometry": json.loads(g), "properties": p}
                for g, p in con.execute(query).fetchall()]
    path = OUT / f"{name}.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features},
                               separators=(",", ":")), "utf-8")
    print(f"{path}: {len(features):,} features", flush=True)


def build_buildings(con) -> None:
    tier = " ".join(f"WHEN {counting.in_zone(t)} THEN '{t}'" for t in TIERS)
    con.execute(f"""
        CREATE TABLE buildings AS
        SELECT CASE {tier} ELSE 'none' END AS tier,
               round(100 * greatest(pct1_share, pct02_share, future_share))::INTEGER
                   AS share_pct,
               round(footprint_sqft)::INTEGER AS sqft,
               round(ground_low_ft)::INTEGER AS ground_ft,
               coalesce(class, '') AS label,
               list_filter(sources, lambda s: coalesce(s.property, '') = '')[1]
                   .dataset AS source,
               b.geometry::GEOMETRY AS geom
        FROM (SELECT * FROM '{counting.BUILDINGS}' WHERE {counting.INCLUDED})
        JOIN 'data/building_elevation_wake.parquet' USING (id)
        JOIN (SELECT id, geometry FROM 'data/buildings_wake.parquet') b USING (id)
    """)
    write_tiles(con, "buildings", "buildings", 13, 15)
    write_geojson(con, """
        SELECT ST_AsGeoJSON(ST_ReducePrecision(ST_Centroid(geom), 0.000001)),
               {'tier': tier}
        FROM buildings WHERE tier <> 'none'
    """, "exposed")

    counts = dict(con.execute(
        "SELECT tier, count(*) FROM buildings GROUP BY tier").fetchall())
    release, flood_date = con.execute("""
        SELECT (SELECT any_value(overture_release) FROM 'data/buildings_wake.parquet'),
               (SELECT max(download_date) FROM 'data/flood_zones_wake.parquet')
    """).fetchone()
    summary = {"total": sum(counts.values()), "counts": counts,
               "headline": counts["floodway"] + counts["pct1"],
               "overture_release": release, "flood_download_date": str(flood_date)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), "utf-8")
    print(summary)


def build_zones(con) -> None:
    # Trim to the county, in steps: the largest polygons are minimal-hazard "X"
    # areas, so drop those before any geometry work.
    cases = " ".join(f"WHEN {rule} THEN '{t}'" for t, rule in ZONES.items())
    con.execute(f"""
        CREATE TABLE county AS
        SELECT ST_MakeValid(geometry::GEOMETRY) AS outline
        FROM 'data/county_wake.parquet';
        CREATE TABLE tiered AS
        SELECT CASE {cases} END AS tier, ST_MakeValid(geometry::GEOMETRY) AS geom
        FROM 'data/flood_zones_wake.parquet'
        WHERE NOT (zone = 'X' AND zone_subtype IS NULL);
        CREATE TABLE nearby AS
        SELECT tier, geom, ST_Within(geom, outline) AS inside
        FROM tiered, county WHERE ST_Intersects(geom, outline);
        CREATE TABLE zones AS
        SELECT tier, geom FROM nearby WHERE inside
        UNION ALL
        SELECT tier, ST_Intersection(geom, outline) FROM nearby, county
        WHERE NOT inside;
    """)
    write_tiles(con, "zones", "zones", 8, 14)
    write_geojson(con, f"""
        SELECT ST_AsGeoJSON(ST_ReducePrecision(ST_Transform(ST_Simplify(
                   ST_Transform(geometry::GEOMETRY, 'EPSG:4326', '{CRS}',
                                always_xy := true), 10),
                   '{CRS}', 'EPSG:4326', always_xy := true), 0.000001)),
               {{'name': name}}
        FROM 'data/county_wake.parquet'
    """, "county")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("buildings", "zones"),
                        help="rebuild just one of the two layers")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; SET geometry_always_xy = true;")
    if args.only != "zones":
        build_buildings(con)
    if args.only != "buildings":
        build_zones(con)


if __name__ == "__main__":
    main()
