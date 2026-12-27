"""Download Overture building footprints for a bounding box to Parquet.

Default area is a box around Wake County (the pilot). The box spills into
neighboring counties; clip to the county boundary in a later step.
"""
import argparse
import json
import urllib.request
from pathlib import Path

import duckdb

STAC_CATALOG = "https://stac.overturemaps.org/catalog.json"
WAKE_BBOX = (-79.00, 35.51, -78.25, 36.08)  # xmin, ymin, xmax, ymax (approximate)


def latest_release() -> str:
    with urllib.request.urlopen(STAC_CATALOG, timeout=60) as response:
        return json.load(response)["latest"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bbox", nargs=4, type=float, default=WAKE_BBOX,
                        metavar=("XMIN", "YMIN", "XMAX", "YMAX"))
    parser.add_argument("--release", help="Overture release; default is the latest")
    parser.add_argument("--out", default="data/buildings_wake.parquet")
    args = parser.parse_args()

    release = args.release or latest_release()
    xmin, ymin, xmax, ymax = args.bbox
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    for extension in ("httpfs", "spatial"):
        con.execute(f"INSTALL {extension}; LOAD {extension};")
    con.execute("SET s3_region='us-west-2';")

    source = (f"s3://overturemaps-us-west-2/release/{release}/"
              "theme=buildings/type=building/*")
    print(f"Release {release}. This can take several minutes.")
    con.execute(f"""
        COPY (
            SELECT id, height, num_floors, class, sources,
                   '{release}' AS overture_release, geometry
            FROM read_parquet('{source}', hive_partitioning=1)
            WHERE bbox.xmin BETWEEN {xmin} AND {xmax}
              AND bbox.ymin BETWEEN {ymin} AND {ymax}
        ) TO '{out.as_posix()}' (FORMAT PARQUET)
    """)
    count = con.execute(f"SELECT count(*) FROM '{out.as_posix()}'").fetchone()[0]
    print(f"Wrote {count:,} buildings to {out} (release {release})")


if __name__ == "__main__":
    main()
