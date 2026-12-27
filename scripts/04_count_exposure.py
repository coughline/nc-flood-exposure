"""Count exposed buildings in Wake County, by flood zone tier.

Exposure means a building sits in a mapped zone. It is not flood risk or damage.
"""
import duckdb

BUILDINGS = "data/building_zones_wake.parquet"
MIN_SHARE = 0.10  # see DECISIONS.md; drops slivers from misplaced outlines

# Small structures are left out of every count, including the total, unless
# they are labeled as homes. Most buildings have no label, so size decides.
MIN_FOOTPRINT_SQFT = 400
HOME_CLASSES = ("apartments", "bungalow", "cabin", "detached", "dormitory",
                "dwelling_house", "house", "houseboat", "residential",
                "semidetached_house", "static_caravan", "stilt_house", "terrace")
INCLUDED = (f"(footprint_sqft >= {MIN_FOOTPRINT_SQFT} "
            f"OR coalesce(class IN {HOME_CLASSES}, false))")


def in_zone(tier: str) -> str:
    """Return a SQL condition that is true when a building counts as in a tier.

    `tier` is "pct1", "floodway", "pct02" or "future". Columns available:
      {tier}_share     share of the footprint inside the zone, 0 to 1
      {tier}_centroid  true when the building's center is inside the zone
      footprint_sqft   building footprint in square feet
    """
    return f"{tier}_share >= {MIN_SHARE}"


def main() -> None:
    headline = in_zone("pct1")
    # Each building counts once: the lower tiers skip buildings already counted.
    counts = {
        "All included buildings": "true",
        "1% annual chance zone (headline)": headline,
        "  of which, in the floodway": f"({headline}) AND ({in_zone('floodway')})",
        "0.2% zone, not in headline": f"NOT ({headline}) AND ({in_zone('pct02')})",
        "Future conditions, not in the above":
            f"NOT ({headline}) AND NOT ({in_zone('pct02')}) AND ({in_zone('future')})",
    }
    con = duckdb.connect()
    source = f"(SELECT * FROM '{BUILDINGS}' WHERE {INCLUDED})"
    total = con.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
    for label, condition in counts.items():
        n = con.execute(
            f"SELECT count(*) FROM {source} WHERE {condition}").fetchone()[0]
        print(f"{label:<36}{n:>9,}{n / total:>9.2%}")


if __name__ == "__main__":
    main()
