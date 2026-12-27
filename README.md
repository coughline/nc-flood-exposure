# Every building's flood exposure

How many buildings in North Carolina sit in mapped floodplains, and where is that exposure concentrated?

This measures **exposure**, not flood risk or damage.

## Plan
1. Pilot on Wake County, then scale to the state.
2. Get building footprints from Overture Maps.
3. Get flood zones (NC Floodplain Mapping Program / FEMA NFHL) and county boundaries.
4. Join buildings to zones; sample ground elevation per building.
5. Audit a random sample by hand and publish the error rate.
6. Build a web map (PMTiles) and county rankings for the portfolio.

## Run the pipeline (PowerShell)
    python -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    python scripts\01_get_buildings.py
    python scripts\02_get_flood_zones.py
    python scripts\03_join_buildings_to_zones.py
    python scripts\04_count_exposure.py
    python scripts\05_draw_audit_sample.py
    python -m http.server 8765 --bind 127.0.0.1 --directory data\audit

Then open http://127.0.0.1:8765 to review the sample. Verdicts stay in that browser until you download the CSV. Save it as `data\audit\audit_verdicts.csv`, then run:

    python scripts\06_audit_results.py

Ground elevation is separate from the exposure counts. It took about 25 minutes for Wake, and continues where it left off if interrupted:

    python scripts\07_sample_elevation.py

## Web map
The page is in `docs`, which GitHub Pages can serve as is. Rebuild its data after any change to the counts, then preview it at http://127.0.0.1:8766:

    python scripts\08_build_map_data.py
    python scripts\serve_map.py

The audit figures in `docs\index.html` are typed in by hand, so update them if the audit or the counting rules change.

## Data and credit
- Buildings: Overture Maps Foundation. Includes data © OpenStreetMap contributors, Microsoft and Esri Community Maps contributors. The building data in `docs\layers` is derived from it and shared under the same [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/).
- Flood zones: NC Floodplain Mapping Program, effective flood hazard areas.
- County boundary: North Carolina Geodetic Survey.
- Ground elevation: NC OneMap, statewide lidar elevation grid (DEM03).
- Basemap: OpenFreeMap, OpenMapTiles and OpenStreetMap contributors.
- Map libraries: MapLibre GL JS and PMTiles (both BSD-3-Clause), copied into `docs\vendor`.
- Font: Familjen Grotesk (SIL Open Font License).
- Audit imagery: NC OneMap, NC Orthoimagery Program.
- Public data only. No work or client data.
