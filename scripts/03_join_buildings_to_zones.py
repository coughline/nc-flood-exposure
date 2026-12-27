"""Measure how much of each Wake County building overlaps each flood zone tier.

This stores measurements only: overlap shares and centroid results. What counts
as "in the floodplain" is decided later, in 04_count_exposure.py.
"""
import argparse
from pathlib import Path

import duckdb

CRS = "EPSG:2264"  # NC State Plane, US survey feet; areas are square feet
TILE_SIZES_FT = (24000, 3000)

# "pct1" includes the floodway. Plain "X" (minimal hazard) is in no tier.
TIERS = {
    "pct1": "in_1pct_zone",
    "floodway": "in_1pct_zone AND zone_subtype = 'FLOODWAY'",
    "pct02": "zone = '0.2 PCT ANNUAL CHANCE FLOOD HAZARD'",
    "future": "zone = 'X' AND zone_subtype = '1 PCT FUTURE CONDITIONS'",
}


def project(column: str) -> str:
    return (f"ST_MakeValid(ST_Transform({column}::GEOMETRY, 'EPSG:4326', "
            f"'{CRS}', always_xy := true))")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    data = args.data_dir.as_posix()
    out = args.data_dir / "building_zones_wake.parquet"
    partial = out.with_suffix(".partial")

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")

    # A building belongs to the county that contains its centroid, so no
    # building is counted in two counties when this scales to the state.
    con.execute(f"""
        CREATE TABLE buildings AS
        WITH county AS (
            SELECT {project('geometry')} AS geom FROM '{data}/county_wake.parquet'
        ), projected AS (
            SELECT * EXCLUDE (geometry), {project('geometry')} AS geom
            FROM '{data}/buildings_wake.parquet'
        )
        SELECT b.*, ST_Centroid(b.geom) AS center, ST_Area(b.geom) AS footprint_sqft
        FROM projected b JOIN county c ON ST_Intersects(c.geom, ST_Centroid(b.geom))
    """)
    print("Buildings in county:",
          con.execute("SELECT count(*) FROM buildings").fetchone()[0], flush=True)

    # Cut zones into square tiles so each building meets small local pieces.
    # Cutting coarse first keeps county-long stream polygons from being
    # compared with thousands of small tiles.
    con.execute(f"""
        CREATE TABLE pieces AS
        SELECT zone, zone_subtype, in_1pct_zone, {project('geometry')} AS geom
        FROM '{data}/flood_zones_wake.parquet'
        WHERE NOT (zone = 'X' AND zone_subtype IS NULL)
    """)
    for size in TILE_SIZES_FT:
        con.execute(f"""
            CREATE OR REPLACE TABLE pieces AS
            WITH columns_cut AS (
                SELECT *, unnest(range(floor(ST_XMin(geom) / {size})::BIGINT,
                                       floor(ST_XMax(geom) / {size})::BIGINT + 1)) AS cx
                FROM pieces
            ), tiles AS (
                SELECT *, unnest(range(floor(ST_YMin(geom) / {size})::BIGINT,
                                       floor(ST_YMax(geom) / {size})::BIGINT + 1)) AS cy
                FROM columns_cut
            ), cut AS (
                SELECT zone, zone_subtype, in_1pct_zone,
                       ST_Intersection(geom, ST_MakeEnvelope(
                           cx * {size}, cy * {size},
                           (cx + 1) * {size}, (cy + 1) * {size})) AS geom
                FROM tiles
            )
            SELECT * FROM cut WHERE ST_Area(geom) > 0
        """)
    print("Zone pieces:",
          con.execute("SELECT count(*) FROM pieces").fetchone()[0], flush=True)

    con.execute("""
        CREATE TABLE matches AS
        SELECT b.id, p.zone, p.zone_subtype, p.in_1pct_zone,
               ST_Intersection(b.geom, p.geom) AS shared,
               ST_Intersects(p.geom, b.center) AS has_center
        FROM buildings b JOIN pieces p ON ST_Intersects(b.geom, p.geom)
    """)

    # Union the shared pieces first: some source zones overlap each other.
    measures = ",\n".join(
        f"coalesce(ST_Area(ST_Union_Agg(shared) FILTER ({rule})), 0) AS {tier}_sqft, "
        f"coalesce(bool_or(has_center) FILTER ({rule}), false) AS {tier}_centroid"
        for tier, rule in TIERS.items())
    columns = ",\n".join(
        f"least(coalesce({tier}_sqft, 0) / footprint_sqft, 1) AS {tier}_share, "
        f"coalesce({tier}_centroid, false) AS {tier}_centroid"
        for tier in TIERS)
    con.execute(f"""
        COPY (
            WITH measured AS (SELECT id, {measures} FROM matches GROUP BY id)
            SELECT b.* EXCLUDE (geom, center), {columns}
            FROM buildings b LEFT JOIN measured USING (id)
        ) TO '{partial.as_posix()}' (FORMAT PARQUET)
    """)
    partial.replace(out)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
