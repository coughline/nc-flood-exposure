"""Sample ground elevation under each included building from the state's lidar grid.

The result is the lowest bare-ground elevation within the footprint, in feet. It
is ground level, not first floor height, and it does not affect exposure counts.

Tiles are processed one at a time and only the results are kept. If a run is
interrupted, running it again continues from the last finished tile.
"""
import argparse
import importlib
import json
import shutil
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
from rasterio.features import rasterize
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

counting = importlib.import_module("04_count_exposure")
audit = importlib.import_module("05_draw_audit_sample")
flood = importlib.import_module("02_get_flood_zones")

DEM_URL = ("https://services.nconemap.gov/secure/rest/services/Elevation/"
           "DEM03/ImageServer/exportImage")
CELL_FT = 3.125     # native cell size; tile edges fall on native cell edges
TILE_FT = 5000      # the server times out on much larger requests
MARGIN_FT = 1250    # lets a building that crosses a tile edge be read whole
OUT = Path("data/building_elevation_wake.parquet")
PARTS = Path("data/elevation_parts")


def fetch_tile(col: int, row: int):
    """Return the elevation grid for one tile, plus its margin, in feet."""
    west, south = col * TILE_FT - MARGIN_FT, row * TILE_FT - MARGIN_FT
    span = TILE_FT + 2 * MARGIN_FT
    cells = int(span / CELL_FT)
    url = DEM_URL + "?" + urllib.parse.urlencode({
        "bbox": f"{west},{south},{west + span},{south + span}",
        "bboxSR": 2264, "imageSR": 2264, "size": f"{cells},{cells}",
        "format": "tiff", "pixelType": "F32", "compression": "LZ77",
        "interpolation": "RSP_NearestNeighbor", "f": "image"})
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers=flood.HEADERS)
            with urllib.request.urlopen(request, timeout=120) as response:
                body = response.read()
            with MemoryFile(body) as memory, memory.open() as image:
                grid = image.read(1, masked=True).filled(np.nan)
            if grid.shape != (cells, cells):
                raise ValueError(f"Unexpected grid size {grid.shape}")
            grid[(grid < -400) | (grid > 7000)] = np.nan  # outside NC's range
            return grid, west, south + span
        except Exception:
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))


def sample_tile(key, buildings) -> str:
    grid, west, north = fetch_tile(*key)
    rows = []
    for building_id, outline, (x0, y0, x1, y1) in buildings:
        # Window of whole cells around the building.
        c0, c1 = int((x0 - west) // CELL_FT), int((x1 - west) // CELL_FT) + 1
        r0, r1 = int((north - y1) // CELL_FT), int((north - y0) // CELL_FT) + 1
        if min(c0, r0) < 0 or max(c1, r1) > grid.shape[0]:
            raise RuntimeError(f"Building {building_id} is larger than the margin")
        window = grid[r0:r1, c0:c1]
        corner = from_origin(west + c0 * CELL_FT, north - r0 * CELL_FT,
                             CELL_FT, CELL_FT)
        inside = rasterize([outline], window.shape, transform=corner).astype(bool)
        values = window[inside]
        values = values[~np.isnan(values)]
        low, mean = ((values.min(), values.mean()) if values.size
                     else (None, None))
        rows.append((building_id, low, mean, values.size))
    part = PARTS / f"{key[0]}_{key[1]}.csv"
    text = "".join(f"{i},,,0\n" if low is None else f"{i},{low:.2f},{mean:.2f},{n}\n"
                   for i, low, mean, n in rows)
    part.with_suffix(".tmp").write_text(text)
    part.with_suffix(".tmp").replace(part)
    return part.name


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="only do this many tiles (test)")
    args = parser.parse_args()
    PARTS.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    # Undo the datum offset: the elevation grid is in native NAD83.
    east, north = (-v for v in audit.DATUM_OFFSET_FT)
    con.execute(f"""
        CREATE TABLE outlines AS
        SELECT id, ST_Affine({audit.project('b.geometry')},
                             1, 0, 0, 1, {east}, {north}) AS geom
        FROM 'data/buildings_wake.parquet' b
        JOIN (SELECT id FROM '{counting.BUILDINGS}' WHERE {counting.INCLUDED})
        USING (id)
    """)
    tiles = defaultdict(list)
    for building_id, outline, *box in con.execute("""
            SELECT id, ST_AsGeoJSON(geom), ST_XMin(geom), ST_YMin(geom),
                   ST_XMax(geom), ST_YMax(geom) FROM outlines""").fetchall():
        key = (int((box[0] + box[2]) / 2 // TILE_FT),
               int((box[1] + box[3]) / 2 // TILE_FT))
        tiles[key].append((building_id, outline, box))
    total = sum(map(len, tiles.values()))

    todo = [k for k in sorted(tiles) if not (PARTS / f"{k[0]}_{k[1]}.csv").exists()]
    todo = todo[:args.limit]
    print(f"{total:,} buildings in {len(tiles)} tiles, {len(todo)} to do", flush=True)
    start = time.time()
    with ThreadPoolExecutor(4) as pool:  # polite to the state's server
        jobs = [pool.submit(sample_tile, k, [(i, json.loads(g), b)
                                             for i, g, b in tiles[k]]) for k in todo]
        for done, job in enumerate(as_completed(jobs), 1):
            job.result()
            if done % 20 == 0 or done == len(jobs):
                print(f"{done}/{len(jobs)} tiles, {time.time() - start:.0f} s",
                      flush=True)
    if args.limit:
        return

    partial = OUT.with_suffix(".partial")
    con.execute(f"""
        COPY (
            SELECT id, ground_low_ft, ground_mean_ft, cells,
                   DATE '{date.today()}' AS download_date
            FROM read_csv('{PARTS.as_posix()}/*.csv', header = false, columns = {{
                'id': 'VARCHAR', 'ground_low_ft': 'DOUBLE',
                'ground_mean_ft': 'DOUBLE', 'cells': 'INTEGER'}})
        ) TO '{partial.as_posix()}' (FORMAT PARQUET)
    """)
    written, unique, blank = con.execute(
        f"SELECT count(*), count(DISTINCT id), count(*) FILTER (cells = 0) "
        f"FROM read_parquet('{partial.as_posix()}')").fetchone()
    if not written == unique == total:
        raise RuntimeError(f"Expected {total} buildings, got {written}. "
                           f"Delete {PARTS} and run again.")
    partial.replace(OUT)
    shutil.rmtree(PARTS)
    print(f"Wrote {written:,} buildings to {OUT}; {blank} have no elevation")


if __name__ == "__main__":
    main()
