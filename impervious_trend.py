"""How much has each coho watershed paved over since 1985? A 41-year impervious cube.

Steps:
1. Read the STAC catalog built by cloud_native.py and open every year's Cloud-Optimized
   GeoTIFF lazily with rioxarray (dask-backed: nothing is read until it's needed).
2. Stack the years into one cube per NLCD download (dimensions year, y, x) and save it
   as Zarr, a chunked, compressed format built for arrays that change over time.
3. For each watershed outline, pick the cube that covers it best, mask the pixels
   inside it, and compute the mean impervious percentage for every year (dask does
   the work chunk by chunk).
4. Summarize the change: 1985 vs 2025, Impervious Cover Model band then and now, and
   the first year each watershed crossed 10% and 25%.

Run (from the repo folder, after cloud_native.py stac and coho_basins.py):
    python impervious_trend.py
"""

import argparse
import math
from pathlib import Path

import dask
import geopandas as gpd
import pandas as pd
import pystac
import rioxarray  # also registers the .rio accessor used below
import xarray as xr
from rasterio.crs import CRS
from rasterio.features import geometry_mask
from shapely.geometry import mapping

from coho_basins import BANDS, IMPERVIOUS_MAX, icm_band

OUT = Path("outputs")
STAC = Path("cloud/stac/collection.json")
ZARR_DIR = Path("cloud/zarr")
CHUNK = 512  # pixels per side in each Zarr chunk; every chunk holds all years
THRESHOLDS = [b for b, _ in BANDS if math.isfinite(b)]  # 10% and 25%


# ---------- 1-2. STAC -> lazy cube -> Zarr ----------

def stac_assets(collection_path):
    """(download_id, year, absolute COG path) for every item in the catalog."""
    collection = pystac.Collection.from_file(str(collection_path))
    rows = []
    for item in collection.get_items(recursive=True):
        rows.append({
            "tile": item.properties["nlcd:download_id"],
            "year": int(item.properties["start_datetime"][:4]),
            "href": item.assets["data"].get_absolute_href(),
        })
    if not rows:
        raise ValueError(f"No items in {collection_path}")
    return pd.DataFrame(rows).sort_values(["tile", "year"]).reset_index(drop=True)


def open_cube(assets, chunk=CHUNK):
    """Stack one download's yearly COGs into a lazy (year, y, x) DataArray.

    Every year must share the same grid; a mismatch is an error rather than a silent
    resample.
    """
    layers, reference = [], None
    for row in assets.itertuples():
        layer = rioxarray.open_rasterio(row.href, chunks={"x": chunk, "y": chunk}).squeeze("band", drop=True)
        grid = (layer.rio.crs, layer.rio.transform(), layer.shape)
        if reference is None:
            reference = grid
        elif grid != reference:
            raise ValueError(f"{row.href} is on a different grid than the first year")
        layers.append(layer)
    cube = xr.concat(layers, dim=pd.Index(assets["year"].to_numpy(), name="year"))
    cube.name = "impervious"
    cube.attrs = {"units": "percent", "valid_max": IMPERVIOUS_MAX, "crs_wkt": reference[0].to_wkt(),
                  "description": "NLCD fractional impervious surface; values above 100 are no data"}
    return cube.chunk({"year": -1, "y": chunk, "x": chunk})


def write_zarr(cube, path):
    """Save the cube as Zarr (skipped if the store already exists)."""
    path = Path(path)
    if path.exists():
        return False
    cube.to_dataset().to_zarr(path, mode="w-", consolidated=False)
    return True


def open_zarr(path):
    cube = xr.open_zarr(path, consolidated=False)["impervious"]
    wkt = cube.attrs.get("crs_wkt")
    if not wkt:
        raise ValueError(f"{path} has no CRS")
    return cube.rio.write_crs(wkt)


# ---------- 3. per-watershed time series ----------

def watershed_trend(cube, geometry):
    """Mean impervious percent and data coverage per year for one outline (in the cube's CRS).

    Pixels count when their center falls inside the outline, the same rule as
    coho_basins.py. Values above 100 are no data and are left out of the mean.
    Returns None if the outline misses the cube entirely.
    """
    minx, miny, maxx, maxy = geometry.bounds
    sub = cube.sel(x=slice(minx, maxx), y=slice(maxy, miny))
    if sub.sizes["x"] == 0 or sub.sizes["y"] == 0:
        return None
    inside = geometry_mask([mapping(geometry)], out_shape=(sub.sizes["y"], sub.sizes["x"]),
                           transform=sub.rio.transform(recalc=True), invert=True)
    n_inside = int(inside.sum())
    if n_inside == 0:
        return None
    values = sub.where(xr.DataArray(inside, dims=("y", "x")))
    valid = values <= IMPERVIOUS_MAX
    mean = values.where(valid).mean(("y", "x"))
    count = valid.sum(("y", "x"))
    mean, count = dask.compute(mean, count)  # one pass over the chunks for both
    return pd.DataFrame({
        "year": mean["year"].to_numpy(),
        "mean_impervious": mean.to_numpy().astype(float),
        "data_coverage": count.to_numpy() / n_inside,
    })


def best_cube(cubes, geometry):
    """The cube whose latest year covers the outline best (first one on a tie), or None."""
    best_key, best_cov = None, 0.0
    for key, cube in cubes.items():
        trend = watershed_trend(cube.isel(year=[-1]), geometry)
        coverage = 0.0 if trend is None else float(trend["data_coverage"].iloc[0])
        if coverage > best_cov:
            best_key, best_cov = key, coverage
    return best_key


# ---------- 4. summary ----------

def first_year_at(trend, threshold):
    """First year the mean reached the threshold; None if it never did."""
    hit = trend[trend["mean_impervious"] >= threshold]
    return int(hit["year"].iloc[0]) if len(hit) else None


def summarize(trend):
    """One row of change statistics for one watershed's yearly trend."""
    trend = trend.dropna(subset=["mean_impervious"]).sort_values("year")
    first, last = trend.iloc[0], trend.iloc[-1]
    row = {
        "first_year": int(first["year"]), "last_year": int(last["year"]),
        "pct_first": round(float(first["mean_impervious"]), 2),
        "pct_last": round(float(last["mean_impervious"]), 2),
        "change_pts": round(float(last["mean_impervious"] - first["mean_impervious"]), 2),
        "band_first": icm_band(first["mean_impervious"]),
        "band_last": icm_band(last["mean_impervious"]),
        "min_coverage": round(float(trend["data_coverage"].min()), 3),
    }
    for t in THRESHOLDS:
        row[f"year_reached_{int(t)}"] = first_year_at(trend, t)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--stac", type=Path, default=STAC)
    parser.add_argument("--zarr-dir", type=Path, default=ZARR_DIR)
    parser.add_argument("--top", type=int, default=None, help="only the N top-ranked watersheds")
    args = parser.parse_args(argv)

    assets = stac_assets(args.stac)
    cubes = {}
    for tile, group in assets.groupby("tile"):
        store = args.zarr_dir / f"nlcd_fctimp_{tile[:8]}.zarr"
        args.zarr_dir.mkdir(parents=True, exist_ok=True)
        cube = open_cube(group)
        wrote = write_zarr(cube, store)
        print(f"{tile[:8]}: {len(group)} years ({group['year'].min()}-{group['year'].max()}), "
              f"{cube.sizes['y']} x {cube.sizes['x']} pixels -> {store} ({'written' if wrote else 'exists'})")
        cubes[tile] = open_zarr(store)

    ranked = pd.read_csv(OUT / "coho_priority_impervious.csv").drop_duplicates("comid")
    names = ranked.set_index("comid")["stream"]
    order = ranked["comid"].astype(int).tolist()
    basins = gpd.read_file(OUT / "coho_basins.geojson")
    basins = basins[basins["comid"].isin(order)]
    if args.top:
        basins = basins[basins["comid"].isin(order[: args.top])]
    crs = CRS.from_user_input(next(iter(cubes.values())).rio.crs)
    basins = basins.to_crs(crs)

    long_rows, summary = [], []
    for comid, geom in zip(basins["comid"].astype(int), basins.geometry):
        key = best_cube(cubes, geom)
        if key is None:
            continue
        trend = watershed_trend(cubes[key], geom)
        trend.insert(0, "comid", comid)
        long_rows.append(trend)
        summary.append({"comid": comid, "stream": names.get(comid), **summarize(trend)})
    trends = pd.concat(long_rows, ignore_index=True)
    change = pd.DataFrame(summary)
    change["rank"] = change["comid"].map({c: i + 1 for i, c in enumerate(order)})
    change = change.sort_values("rank")
    trends.to_csv(OUT / "impervious_trend.csv", index=False)

    for t in THRESHOLDS:
        change[f"year_reached_{int(t)}"] = change[f"year_reached_{int(t)}"].astype("Int64")
    change.to_csv(OUT / "impervious_change.csv", index=False)

    first, last = int(change["first_year"].min()), int(change["last_year"].max())
    print(f"\n{len(change)} watersheds, {first}-{last}")
    print(f"Median change: {change['change_pts'].median():+.1f} percentage points")
    moved = change[change["band_first"] != change["band_last"]]
    print(f"Watersheds that moved into a worse Impervious Cover Model band: {len(moved)}")
    print(moved.groupby(["band_first", "band_last"]).size().to_string())
    for t in THRESHOLDS:
        col = change[f"year_reached_{int(t)}"]
        print(f"{int(t)}%+ paved: {(col == first).sum()} already by {first}, "
              f"{((col > first) & col.notna()).sum()} crossed since, {col.isna().sum()} still below")

    def when(year):
        return "-" if pd.isna(year) else (f"by {first}" if year == first else str(int(year)))

    table = change.assign(**{c: change[c].map(when) for c in ("year_reached_10", "year_reached_25")})
    cols = ["comid", "stream", "pct_first", "pct_last", "change_pts", "year_reached_10", "year_reached_25"]
    print(f"\nTop-ranked watersheds (percent paved {first} and {last}):")
    print(table[cols].head(15).to_string(index=False))
    print("\nBiggest increases:")
    print(table.sort_values("change_pts", ascending=False)[cols].head(10).to_string(index=False))
    print("\nWrote outputs/impervious_trend.csv and outputs/impervious_change.csv")


if __name__ == "__main__":
    main()
