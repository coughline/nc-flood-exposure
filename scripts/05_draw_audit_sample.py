"""Draw the hand audit sample and build a local page for reviewing it.

Four groups are sampled at different rates, so results must be weighted back by
group (population / sampled) before quoting an overall error rate. The page is
shuffled and does not show the group, so it cannot sway the reviewer.
"""
import csv
import importlib
import json
import random
from pathlib import Path

import duckdb

counting = importlib.import_module("04_count_exposure")

SEED = 20261226
OUT = Path("data/audit")
TEMPLATE = Path(__file__).with_name("audit_template.html")
CRS = "EPSG:2264"  # NC State Plane, US survey feet
# The state's server moves zones from NAD83 to WGS84 on export, but DuckDB
# treats the two as equal. Projected zones therefore sit this far (feet east,
# north) from native NAD83, which the imagery uses. Measured in Wake County.
DATUM_OFFSET_FT = (-0.78, 2.56)

EXPOSED = counting.in_zone("pct1")
NEAR_MISS = f"pct1_share > 0 AND NOT ({EXPOSED})"
# (group, condition, sample size); outline_source is defined in main().
GROUPS = [
    ("exposed_osm", f"{EXPOSED} AND outline_source = 'OpenStreetMap'", 120),
    ("exposed_microsoft",
     f"{EXPOSED} AND outline_source = 'Microsoft ML Buildings'", 50),
    ("exposed_esri", f"{EXPOSED} AND outline_source = 'Esri Community Maps'", 30),
    ("near_miss", NEAR_MISS, 100),
]


def project(column: str) -> str:
    return (f"ST_MakeValid(ST_Transform({column}::GEOMETRY, 'EPSG:4326', "
            f"'{CRS}', always_xy := true))")


def main() -> None:
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    # A source entry with no property describes the outline itself; others
    # describe a single attribute, such as height.
    con.execute(f"""
        CREATE TABLE included AS
        SELECT *, list_filter(sources, lambda s: coalesce(s.property, '') = '')[1]
                  .dataset AS outline_source
        FROM '{counting.BUILDINGS}' WHERE {counting.INCLUDED}
    """)

    rng = random.Random(SEED)
    sample = []
    for group, condition, size in GROUPS:
        ids = [row[0] for row in con.execute(
            f"SELECT id FROM included WHERE {condition} ORDER BY id").fetchall()]
        sample += [(i, group, len(ids), size) for i in rng.sample(ids, size)]
        print(f"{group:<20}{size:>5} of {len(ids):,}")
    rng.shuffle(sample)

    con.execute("CREATE TABLE sample (n INTEGER, id VARCHAR)")
    con.executemany("INSERT INTO sample VALUES (?, ?)",
                    [(n, row[0]) for n, row in enumerate(sample, 1)])
    # "reach" is half the default view width; zones are kept for 4x zoom out.
    con.execute(f"""
        CREATE TABLE shapes AS
        WITH outlines AS (
            SELECT s.n, s.id, {project('b.geometry')} AS geom
            FROM sample s JOIN 'data/buildings_wake.parquet' b USING (id)
        )
        SELECT *, (ST_XMin(geom) + ST_XMax(geom)) / 2 AS x,
               (ST_YMin(geom) + ST_YMax(geom)) / 2 AS y,
               greatest(125, 1.25 * (ST_XMax(geom) - ST_XMin(geom)),
                        1.7 * (ST_YMax(geom) - ST_YMin(geom))) AS reach
        FROM outlines
    """)
    con.execute(f"""
        CREATE TABLE zones AS
        SELECT {project('geometry')} AS geom
        FROM 'data/flood_zones_wake.parquet' WHERE in_1pct_zone
    """)
    rows = con.execute("""
        WITH near AS (
            SELECT s.n, ST_Union_Agg(ST_Intersection(z.geom, ST_MakeEnvelope(
                       x - 4 * reach, y - 4 * reach, x + 4 * reach, y + 4 * reach
                   ))) AS geom
            FROM shapes s JOIN zones z ON ST_Intersects(z.geom, ST_MakeEnvelope(
                       x - 4 * reach, y - 4 * reach, x + 4 * reach, y + 4 * reach))
            GROUP BY s.n
        )
        SELECT s.n, s.id, x, y, reach, ST_AsGeoJSON(s.geom), ST_AsGeoJSON(near.geom),
               ST_X(c), ST_Y(c)
        FROM (SELECT *, ST_Transform(ST_Centroid(geom), 'EPSG:2264', 'EPSG:4326',
                                     always_xy := true) AS c FROM shapes) s
        JOIN near USING (n) ORDER BY s.n
    """).fetchall()
    if len(rows) != len(sample):
        raise RuntimeError(f"Expected {len(sample)} buildings, got {len(rows)}")

    def path(geojson: str, x: float, y: float) -> str:
        """Turn a geometry into an SVG path in feet from the view center."""
        def rings(g):
            if g["type"] == "Polygon":
                yield from g["coordinates"]
            elif g["type"] == "MultiPolygon":
                for polygon in g["coordinates"]:
                    yield from polygon
            elif g["type"] == "GeometryCollection":
                for part in g["geometries"]:
                    yield from rings(part)
        return "".join(
            "M" + "L".join(f"{p[0] - x:.1f},{y - p[1]:.1f}" for p in ring) + "Z"
            for ring in rings(json.loads(geojson)))

    items = [{"n": n, "id": i, "x": round(x - DATUM_OFFSET_FT[0], 2),
              "y": round(y - DATUM_OFFSET_FT[1], 2),
              "reach": round(reach, 1), "outline": path(outline, x, y),
              "zone": path(zone, x, y), "lon": round(lon, 6), "lat": round(lat, 6)}
             for n, i, x, y, reach, outline, zone, lon, lat in rows]

    OUT.mkdir(parents=True, exist_ok=True)
    page = TEMPLATE.read_text("utf-8").replace("__SEED__", str(SEED)).replace(
        "__ITEMS__", json.dumps(items, separators=(",", ":")))
    (OUT / "index.html").write_text(page, "utf-8")
    with open(OUT / "sample.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["n", "id", "group", "group_population", "group_sampled"])
        writer.writerows((n, *row) for n, row in enumerate(sample, 1))
    print(f"Wrote {OUT / 'index.html'} and {OUT / 'sample.csv'}")


if __name__ == "__main__":
    main()
