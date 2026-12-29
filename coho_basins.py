"""How paved is each coho stream's watershed?

Tire-wear runoff reaches a stream from the road crossing, but also from every
parking lot, street and roof upstream. The more of a watershed is paved
(impervious), the more rain runs straight into the stream instead of soaking in.
Stream scientists use a rule of thumb, the Impervious Cover Model (Schueler):
streams start to degrade above about 10% impervious cover, and above 25% they
rarely support healthy aquatic life.

This script:
  1. Picks the documented coho crossings on small and medium streams that passed
     the checks in coho_streamsize.py (big rivers dilute runoff; see the README).
  2. Downloads each stream's upstream watershed outline from USGS's NLDI (cached).
  3. Measures the watershed's average impervious cover from the NLCD Fractional
     Impervious Surface raster (each 30 m pixel holds 0-100 percent pavement).
  4. Turns the most-paved pixels (50%+ impervious) in the top watersheds into
     polygons with eo-toolkit, the open-source tool I contributed feature
     extraction to, and checks its geodesic areas against a pixel count.
  5. Ranks crossings by traffic within each impervious-cover band.

Run (needs internet for step 2, and the NLCD raster(s) you downloaded):
    python coho_basins.py --impervious "path\\to\\nlcd_impervious.tif"
    python coho_basins.py --impervious south.tif north.tif   (two downloads covering different areas)

Writes:
    outputs/coho_basins_impervious.csv   one row per crossing, with its watershed's numbers
    outputs/coho_priority_impervious.csv  documented small/medium crossings, ranked
    outputs/coho_basins.geojson          watershed outlines with their numbers (for the map)
    outputs/high_impervious_patches.geojson  50%+ impervious patches in the top watersheds
"""

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

NLDI = "https://api.water.usgs.gov/nldi/linked-data"
OUT = Path("outputs")
BASIN_CACHE = OUT / "basins"

# NLCD Fractional Impervious Surface: 0-100 = percent impervious; anything else
# (127 in NLCD files) means "no data" (outside the map, or open water edge cases).
IMPERVIOUS_MAX = 100
HIGH_IMPERVIOUS = 50  # percent; pixels at or above this become patches on the map

# Impervious Cover Model bands (Schueler; Center for Watershed Protection)
BANDS = [(10, "sensitive (<10%)"), (25, "impacted (10-25%)"), (math.inf, "non-supporting (25%+)")]

PIXEL_M = 30.0  # NLCD pixels are 30 m on a side


# ---------- choosing crossings and labeling (no internet; tested) ----------

def select_crossings(c):
    """Documented coho crossings on small or medium streams whose matches passed every check.

    A crossing whose WDFW stream name disagrees with the national stream dataset's name
    ("different names") is left out: it may be matched to the wrong stream segment, and the
    map already treats those crossings as needing review.
    """
    keep = (
        (c["evidence"] == "Documented now")
        & (c["size_check"] == "ok")
        & c["size_class"].isin(["small (<10 sq mi)", "medium (10-100 sq mi)"])
        & c["comid"].notna()
    )
    if "name_status" in c.columns:
        keep &= c["name_status"] != "different names"
    return c[keep].copy()


def outline_check(outline_km2, nhd_km2, low=0.5, high=2.0):
    """Compare a watershed outline's area with the drainage area NHDPlus lists for the segment.

    The two come from the same national dataset, so they should roughly agree. An outline
    more than twice as big (or under half as big) means NLDI returned a different watershed
    than the one the crossing was matched to.
    """
    try:
        ratio = float(outline_km2) / float(nhd_km2)
    except (TypeError, ValueError, ZeroDivisionError):
        return "unknown"
    if math.isnan(ratio):
        return "unknown"
    if ratio > high:
        return "outline too large"
    if ratio < low:
        return "outline too small"
    return "ok"


def icm_band(mean_impervious):
    """The Impervious Cover Model band for a watershed's average impervious percent."""
    if mean_impervious is None or (isinstance(mean_impervious, float) and math.isnan(mean_impervious)):
        return "no data"
    for limit, label in BANDS:
        if mean_impervious < limit:
            return label
    return BANDS[-1][1]


def impervious_summary(values):
    """Average impervious cover and coverage from the pixel values inside one watershed.

    `values` is every pixel value inside the watershed outline. Values above 100
    are NLCD's "no data" code and are left out. Returns the mean impervious
    percent, the share of the watershed at 50%+ impervious, how many valid pixels
    were used, and what fraction of the watershed had data.
    """
    values = np.asarray(values).ravel()
    if values.size == 0:
        return {"mean_impervious": float("nan"), "pct_high_impervious": float("nan"),
                "valid_pixels": 0, "data_coverage": 0.0}
    valid = values[(values >= 0) & (values <= IMPERVIOUS_MAX)]
    if valid.size == 0:
        return {"mean_impervious": float("nan"), "pct_high_impervious": float("nan"),
                "valid_pixels": 0, "data_coverage": 0.0}
    return {
        "mean_impervious": float(valid.mean()),
        "pct_high_impervious": float(100.0 * (valid >= HIGH_IMPERVIOUS).mean()),
        "valid_pixels": int(valid.size),
        "data_coverage": float(valid.size / values.size),
    }


def best_coverage(candidates):
    """Pick the raster that covers a watershed best.

    MRLC limits each download to 100,000 km2, so a region can take several
    downloads. `candidates` is a list of (raster_index, summary) pairs for one
    watershed; the summary with the most data coverage wins (first one on a tie).
    """
    best_index, best = None, impervious_summary([])
    for index, summary in candidates:
        if summary["data_coverage"] > best["data_coverage"]:
            best_index, best = index, summary
    return best_index, best


def rank_by_impervious(c):
    """Rank crossings by traffic inside each Impervious Cover Model band, worst band first."""
    order = {label: i for i, (_, label) in enumerate(reversed(BANDS))}
    c = c[c["icm_band"].isin(order)].copy()
    c["band_order"] = c["icm_band"].map(order)
    c = c.sort_values(["band_order", "aadt"], ascending=[True, False])
    c["rank_in_band"] = c.groupby("icm_band").cumcount() + 1
    return c.drop(columns="band_order")


# ---------- watershed outlines from NLDI (cached; needs internet) ----------

def basin_geojson(comid, session=None, cache_dir=BASIN_CACHE, pause=0.2):
    """The upstream watershed outline for one NHDPlus stream (COMID), from NLDI, cached as a file."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{int(comid)}.geojson"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    session = session or requests.Session()
    for attempt in range(3):
        try:
            r = session.get(f"{NLDI}/comid/{int(comid)}/basin", params={"f": "json"}, timeout=60)
            if r.status_code == 200:
                data = r.json()
                path.write_text(json.dumps(data), encoding="utf-8")
                time.sleep(pause)
                return data
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    return None


# ---------- measuring impervious cover (needs the NLCD raster) ----------

def basin_pixels(raster, geometry):
    """Pixel values inside one watershed, read only for that watershed's window."""
    from rasterio.mask import mask

    data, transform = mask(raster, [geometry], crop=True, filled=False)
    band = data[0]
    return band.compressed(), band, transform


def patches_with_eo_toolkit(band, transform, crs, destination, min_area_m2=0.0):
    """Polygonize 50%+ impervious pixels with eo-toolkit; return its summary and the pixel-count area.

    The pixel-count area (number of high pixels x 900 m2) is an independent check
    on eo-toolkit's geodesic areas: they should agree within a few percent in an
    equal-area projection like NLCD's.
    """
    from eo_toolkit.io.metadata import RasterMetadata
    from eo_toolkit.postprocessing.features import extract_features

    values = np.ma.filled(band, 255).astype("uint8")
    high = ((values >= HIGH_IMPERVIOUS) & (values <= IMPERVIOUS_MAX)).astype("uint8")
    meta = RasterMetadata(crs=crs, transform=transform, width=int(high.shape[1]),
                          height=int(high.shape[0]), count=1, dtype="uint8", nodata=None)
    summary = extract_features(high, destination, foreground_classes=[1], raster_metadata=meta,
                               min_area_m2=min_area_m2, precision=6)
    pixel_area_m2 = float(high.sum()) * abs(transform.a * transform.e)
    return summary, pixel_area_m2


def main(argv=None):
    import geopandas as gpd
    import rasterio
    from shapely.geometry import shape

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--impervious", required=True, nargs="+",
                        help="NLCD Fractional Impervious Surface GeoTIFF(s); give several to cover a larger area")
    parser.add_argument("--top", type=int, default=15, help="watersheds to turn into patch polygons")
    args = parser.parse_args(argv)

    crossings = pd.read_csv(OUT / "coho_crossings_streamsize.csv", dtype={"rid": str})
    chosen = select_crossings(crossings)
    comids = sorted(chosen["comid"].astype(int).unique())
    print(f"{len(chosen)} crossings on {len(comids)} streams. Downloading watershed outlines (cached)...")

    session = requests.Session()
    outlines = {}
    for i, comid in enumerate(comids, 1):
        data = basin_geojson(comid, session)
        if data and data.get("features"):
            outlines[comid] = shape(data["features"][0]["geometry"])
        if i % 25 == 0:
            print(f"  {i}/{len(comids)}")
    print(f"  got {len(outlines)} of {len(comids)} outlines")

    basins = gpd.GeoDataFrame({"comid": list(outlines)}, geometry=list(outlines.values()), crs="EPSG:4326")
    # outline area in an equal-area projection (NAD83 / Conus Albers), for the outline check
    basins["outline_km2"] = basins.to_crs("EPSG:5070").area / 1e6
    rows, best_raster = [], {}
    sources = [rasterio.open(path) for path in args.impervious]
    try:
        for i, src in enumerate(sources):
            print(f"Raster {i + 1}: {src.crs.to_string() if src.crs else 'no CRS'}, {src.res[0]:.0f} m pixels")
        in_raster_crs = basins.to_crs(sources[0].crs)
        for comid, geom in zip(in_raster_crs["comid"], in_raster_crs.geometry):
            candidates = []
            for i, src in enumerate(sources):
                try:
                    values, _, _ = basin_pixels(src, geom.__geo_interface__)
                    candidates.append((i, impervious_summary(values)))
                except ValueError:  # watershed doesn't overlap this raster
                    candidates.append((i, impervious_summary([])))
            index, stats_ = best_coverage(candidates)
            best_raster[comid] = index
            rows.append({"comid": comid, **stats_})
    finally:
        for src in sources:
            src.close()
    stats = pd.DataFrame(rows)
    stats["icm_band"] = stats["mean_impervious"].map(icm_band)

    stats = stats.merge(basins[["comid", "outline_km2"]], on="comid", how="left")
    result = chosen.merge(stats, on="comid", how="left")
    result["icm_band"] = result["icm_band"].fillna("no data")
    result["outline_check"] = [outline_check(o, n) for o, n in zip(result["outline_km2"], result["area_km2"])]
    result.to_csv(OUT / "coho_basins_impervious.csv", index=False)

    full_data = result["data_coverage"] >= 0.95
    outline_ok = result["outline_check"] == "ok"
    usable = result[full_data & outline_ok]
    ranked = rank_by_impervious(usable)
    ranked.to_csv(OUT / "coho_priority_impervious.csv", index=False)

    basins = basins.drop(columns="outline_km2").merge(stats, on="comid")
    basins["outline_check"] = basins["comid"].map(result.drop_duplicates("comid").set_index("comid")["outline_check"])
    basins = basins[basins["outline_check"] == "ok"]
    basins.to_file(OUT / "coho_basins.geojson", driver="GeoJSON")

    # eo-toolkit patches for the top watersheds (worst band, busiest crossings)
    top = ranked.drop_duplicates("comid").head(args.top)
    patches = OUT / "high_impervious_patches.geojson"
    features, checks = [], []
    for comid in top["comid"].astype(int):
        with rasterio.open(args.impervious[best_raster[comid]]) as src:
            geom = in_raster_crs.loc[in_raster_crs["comid"] == comid].geometry.iloc[0]
            _, band, transform = basin_pixels(src, geom.__geo_interface__)
            tmp = OUT / f"_patches_{comid}.geojson"
            tmp.unlink(missing_ok=True)
            _summary, pixel_area = patches_with_eo_toolkit(band, transform, src.crs, tmp)
            part = json.loads(tmp.read_text(encoding="utf-8"))
            tmp.unlink()
            for f in part["features"]:
                f["properties"]["comid"] = comid
            features += part["features"]
            eo_area = sum(f["properties"]["area_m2"] for f in part["features"])
            checks.append((comid, len(part["features"]), eo_area, pixel_area))
    patches.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")

    print("\nImpervious Cover Model bands (documented small/medium crossings with full data):")
    print(ranked["icm_band"].value_counts().to_string())
    print(f"\nLeft out for incomplete raster coverage: {(~full_data).sum()}")
    bad = result[~outline_ok]
    print(f"Left out because the watershed outline doesn't match the stream segment: {len(bad)}")
    if len(bad):
        print(bad[["rid", "arm", "stream", "nhd_name", "area_km2", "outline_km2", "outline_check"]]
              .to_string(index=False, float_format=lambda v: f"{v:.1f}"))
    print("\nBusiest crossings in the most-paved band:")
    cols = ["rid", "arm", "stream", "aadt", "area_mi2", "mean_impervious", "icm_band"]
    print(ranked[cols].head(15).to_string(index=False, float_format=lambda v: f"{v:.1f}"))
    print("\neo-toolkit area check (50%+ impervious patches vs. pixel count):")
    for comid, n, eo_area, pixel_area in checks:
        diff = 100 * (eo_area - pixel_area) / pixel_area if pixel_area else 0.0
        print(f"  COMID {comid}: {n} patches, {eo_area / 1e6:.2f} km2 vs {pixel_area / 1e6:.2f} km2 ({diff:+.1f}%)")
    print("\nWrote outputs/coho_basins_impervious.csv, coho_priority_impervious.csv, "
          "coho_basins.geojson, high_impervious_patches.geojson")


if __name__ == "__main__":
    main()
