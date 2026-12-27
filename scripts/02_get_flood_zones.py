"""Download NCFMP effective flood zones and the Wake County boundary to Parquet.

Flood zones cover the same box as the buildings, not just Wake County, so a
building on the county line still meets zones filed under a neighboring county.
Every zone is kept, including minimal-hazard "X" polygons: filter by zone
before joining to buildings.
"""
import argparse
import json
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import duckdb

FLOOD_URL = ("https://spartagis.ncem.org/arcgis/rest/services/Public/"
             "FRIS_FloodZones/MapServer/2/query")
# NC Geodetic Survey: the state's official county boundaries.
COUNTY_URL = ("https://services1.arcgis.com/YBWrN5qiESVpqi92/arcgis/rest/services/"
              "ncgs_state_county_boundary/FeatureServer/0/query")
WAKE_BBOX = (-79.00, 35.51, -78.25, 36.08)  # same box as 01_get_buildings.py
WAKE_FIPS = "183"
BATCH_SIZE = 250
# The state server returns 403 to Python's default client name.
HEADERS = {"User-Agent": "geodata-download-script/1.0"}


def query(url: str, **params) -> dict:
    """POST a query to an ArcGIS service, retrying temporary failures."""
    body = urllib.parse.urlencode(params).encode()
    request = urllib.request.Request(url, body, HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                result = json.load(response)
            # ArcGIS reports errors inside a normal HTTP 200 response.
            if "error" in result:
                raise RuntimeError(result["error"])
            return result
        except (OSError, RuntimeError, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def get_flood_zones(bbox) -> list:
    ids = query(FLOOD_URL, where="1=1", returnIdsOnly="true", f="json",
                geometry=",".join(map(str, bbox)), inSR=4326,
                geometryType="esriGeometryEnvelope",
                spatialRel="esriSpatialRelIntersects")["objectIds"]
    batches = [ids[i:i + BATCH_SIZE] for i in range(0, len(ids), BATCH_SIZE)]

    def get_batch(batch):
        return query(FLOOD_URL, objectIds=",".join(map(str, batch)),
                     outFields="OBJECTID,ZONE_LID_VALUE,ZONESUB_LID_VALUE,"
                               "SFHA_TF,CO_FIPS,METAID,SHAPE.area",
                     outSR=4326, f="geojson")["features"]

    with ThreadPoolExecutor(4) as pool:
        features = [f for batch in pool.map(get_batch, batches) for f in batch]

    received = {f["properties"]["OBJECTID"] for f in features if f["geometry"]}
    if received != set(ids) or len(features) != len(ids):
        raise RuntimeError(f"Expected {len(ids)} zones, received {len(received)}")
    return features


def save(con, features: list, columns: str, out: Path) -> None:
    """Write features to Parquet, replacing the old file only on success."""
    partial = out.with_suffix(".partial")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "features.geojson"
        source.write_text(json.dumps(
            {"type": "FeatureCollection", "features": features}), "utf-8")
        con.execute(f"""
            COPY (
                SELECT {columns}, DATE '{date.today()}' AS download_date,
                       geom AS geometry
                FROM ST_Read('{source.as_posix()}')
            ) TO '{partial.as_posix()}' (FORMAT PARQUET)
        """)
    partial.replace(out)
    print(f"Wrote {len(features):,} features to {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("data"))
    parser.add_argument("--only", choices=("county", "zones"),
                        help="download just one of the two layers")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")

    if args.only != "zones":
        county = query(COUNTY_URL, where=f"FIPS='{WAKE_FIPS}'",
                       outFields="FIPS,County", outSR=4326,
                       f="geojson")["features"]
        if len(county) != 1:
            raise RuntimeError(f"Expected 1 county, received {len(county)}")
        save(con, county, "FIPS AS county_fips, County AS name",
             args.out_dir / "county_wake.parquet")

    if args.only != "county":
        save(con, get_flood_zones(WAKE_BBOX), """
             OBJECTID AS source_id, ZONE_LID_VALUE AS zone,
             ZONESUB_LID_VALUE AS zone_subtype, SFHA_TF = 1 AS in_1pct_zone,
             CO_FIPS AS county_fips, METAID AS source_metadata_id,
             "SHAPE.area" AS source_area_sqft""",
             args.out_dir / "flood_zones_wake.parquet")


if __name__ == "__main__":
    main()
