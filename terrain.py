"""Delineate the watershed above each coho crossing from a 3DEP elevation model, and check it against NLDI.

Steps for one crossing:
1. Read USGS 3DEP 1/3 arc-second (~10 m) elevation for the area straight from AWS's public S3 bucket.
   The tiles are Cloud-Optimized GeoTIFFs, so only the needed window is downloaded.
2. Reproject to UTM zone 10N (metres) on a 10 m grid.
3. Hydro-condition: fill sinks with a priority-flood so every cell can drain to the edge.
4. Flow direction (D8: each cell drains to its steepest downhill neighbour) and flow accumulation.
   Before filling, the NHDPlus stream lines are "burned" into the DEM (hydro-enforcement). Bare-earth
   elevation models show highway embankments as solid walls, because the culverts under them are
   invisible, so without burning, water appears dammed behind the road ("digital dams").
5. Snap the crossing to the strongest burned stream cell nearby, and collect every cell that drains to it.
6. Compare that watershed with the NLDI outline (area ratio and overlap).

Run (from the repo folder, after coho_basins.py has cached the NLDI outlines):
    python terrain.py --top 5
"""

import argparse
import heapq
import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
import requests
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize, shapes
from rasterio.merge import merge
from rasterio.transform import rowcol
from rasterio.warp import calculate_default_transform, reproject, transform_geom
from shapely.geometry import Point, mapping, shape
from shapely.ops import unary_union

OUT = Path("outputs")
BASIN_CACHE = OUT / "basins"
FLOWLINE_CACHE = OUT / "flowlines"
NLDI = "https://api.water.usgs.gov/nldi/linked-data"
DEM_CACHE = OUT / "terrain"
UTM = "EPSG:26910"  # NAD83 / UTM zone 10N, metres
CELL = 10.0
THREEDEP = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current"

# D8 neighbours: (row offset, column offset); index into this list is the flow direction code
NEIGHBOURS = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]


# ---------- 1-2. elevation from AWS ----------

def tile_names(west, south, east, north):
    """3DEP 1/3 arc-second tiles covering a box. Tiles are named by their north-west corner.

    >>> tile_names(-122.4, 47.2, -122.3, 47.3)
    ['n48w123']
    """
    names = []
    for lat in range(math.floor(south), math.floor(north) + 1):
        for lon in range(math.floor(west), math.floor(east) + 1):
            names.append(f"n{lat + 1:02d}w{abs(lon):03d}")
    return names


def tile_url(name):
    return f"{THREEDEP}/{name}/USGS_13_{name}.tif"


def read_dem(bounds_deg, dst_crs=UTM, cell=CELL):
    """Read 3DEP for a lon/lat box from AWS and reproject it to a metric grid.

    Returns (elevation array in metres with NaN for no data, affine transform).
    """
    west, south, east, north = bounds_deg
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif"):
        sources = [rasterio.open(f"/vsicurl/{tile_url(n)}") for n in tile_names(west, south, east, north)]
        try:
            mosaic, src_transform = merge(sources, bounds=(west, south, east, north))
            src_crs = sources[0].crs
            nodata = sources[0].nodata
        finally:
            for s in sources:
                s.close()
    band = mosaic[0].astype("float64")
    if nodata is not None:
        band[band == nodata] = np.nan
    height, width = band.shape
    transform, w, h = calculate_default_transform(
        src_crs, dst_crs, width, height, west, south, east, north, resolution=cell)
    out = np.full((h, w), np.nan, dtype="float64")
    reproject(band, out, src_transform=src_transform, src_crs=src_crs, dst_transform=transform,
              dst_crs=dst_crs, resampling=Resampling.bilinear, src_nodata=np.nan, dst_nodata=np.nan)
    return out, transform


# ---------- 3. hydro-conditioning ----------

def upstream_flowlines(comid, cache_dir=FLOWLINE_CACHE, distance_km=100):
    """NHDPlus stream lines upstream of a COMID (the stream itself and its tributaries), from NLDI, cached."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{int(comid)}.geojson"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    r = requests.get(f"{NLDI}/comid/{int(comid)}/navigation/UT/flowlines",
                     params={"distance": distance_km}, timeout=120)
    r.raise_for_status()
    data = r.json()
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def burn_streams(dem, transform, lines, depth=10.0):
    """Lower the DEM along stream lines so water follows the mapped streams through road embankments.

    `lines` are shapely geometries in the DEM's coordinate system. Returns the burned DEM and the
    boolean stream mask. No-data cells stay no-data.
    """
    if not lines:
        return dem.copy(), np.zeros(dem.shape, dtype=bool)
    mask = rasterize([(g, 1) for g in lines], out_shape=dem.shape, transform=transform,
                     fill=0, all_touched=True, dtype="uint8").astype(bool)
    mask &= np.isfinite(dem)
    burned = dem.copy()
    burned[mask] -= depth
    return burned, mask


def priority_flood_fill(dem, epsilon=1e-4):
    """Fill sinks so every cell has a downhill path to the edge of the data (Barnes et al. 2014).

    Starts from the edge cells and walks inward from the lowest cell outward. A cell that sits
    lower than the cell it was reached from is raised just above it (by `epsilon`), which removes
    pits and also gives flat areas a slight slope so water keeps moving.
    No-data cells (NaN) count as edges.
    """
    filled = dem.astype("float64").copy()
    rows, cols = filled.shape
    nodata = np.isnan(filled)
    closed = nodata.copy()
    # seed cells: the grid border, plus any cell touching no-data
    padded = np.pad(nodata, 1, constant_values=True)
    touches_nodata = np.zeros_like(nodata)
    for dr, dc in NEIGHBOURS:
        touches_nodata |= padded[1 + dr:1 + dr + rows, 1 + dc:1 + dc + cols]
    seeds = touches_nodata & ~nodata
    heap = [(filled[r, c], i, r, c) for i, (r, c) in enumerate(zip(*np.nonzero(seeds)))]
    heapq.heapify(heap)
    closed |= seeds
    counter = len(heap)
    while heap:
        z, _, r, c = heapq.heappop(heap)
        for dr, dc in NEIGHBOURS:
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and not closed[nr, nc]:
                closed[nr, nc] = True
                if filled[nr, nc] <= z:
                    filled[nr, nc] = z + epsilon
                heapq.heappush(heap, (filled[nr, nc], counter, nr, nc))
                counter += 1
    return filled


# ---------- 4. flow direction and accumulation ----------

def d8_receivers(filled, cell=CELL):
    """For each cell, the flat index of the neighbour it drains to (steepest drop), or -1.

    Distance to diagonal neighbours is cell * sqrt(2), so a diagonal drop must be steeper to win.
    Edge cells with no lower neighbour inside the grid get -1 (they drain off the map).
    """
    rows, cols = filled.shape
    padded = np.pad(filled, 1, constant_values=np.nan)
    best_slope = np.zeros((rows, cols))
    best_dir = np.full((rows, cols), -1, dtype="int64")
    for k, (dr, dc) in enumerate(NEIGHBOURS):
        neighbour = padded[1 + dr:1 + dr + rows, 1 + dc:1 + dc + cols]
        distance = cell * (math.sqrt(2) if dr and dc else 1.0)
        with np.errstate(invalid="ignore"):
            slope = (filled - neighbour) / distance
        better = np.nan_to_num(slope, nan=-np.inf) > best_slope
        best_slope[better] = slope[better]
        best_dir[better] = k
    receivers = np.full(rows * cols, -1, dtype="int64")
    flat_dir = best_dir.ravel()
    idx = np.arange(rows * cols)
    has = flat_dir >= 0
    dr = np.array([d[0] for d in NEIGHBOURS])[flat_dir[has]]
    dc = np.array([d[1] for d in NEIGHBOURS])[flat_dir[has]]
    receivers[idx[has]] = (idx[has] // cols + dr) * cols + (idx[has] % cols + dc)
    receivers[np.isnan(filled).ravel()] = -1
    return receivers


def flow_accumulation(filled, receivers):
    """Number of cells (including itself) that drain through each cell.

    Cells are processed from highest to lowest, so every cell's total is complete before it is
    handed to its downhill neighbour.
    """
    flat = filled.ravel()
    order = np.argsort(-np.nan_to_num(flat, nan=-np.inf), kind="stable")
    acc = np.where(np.isnan(flat), 0, 1).astype("int64")
    for i in order:
        j = receivers[i]
        if j >= 0:
            acc[j] += acc[i]
    return acc.reshape(filled.shape)


# ---------- 5. watershed above a point ----------

def snap_to_flow(acc, row, col, radius_cells=5, stream_mask=None):
    """Move a point to the cell with the most flow within `radius_cells` (crossings rarely sit exactly on the grid's stream).

    With a `stream_mask`, only burned stream cells are candidates, so the point can't land on a
    roadside ditch that happens to carry more flow nearby.
    """
    rows, cols = acc.shape
    r0, r1 = max(0, row - radius_cells), min(rows, row + radius_cells + 1)
    c0, c1 = max(0, col - radius_cells), min(cols, col + radius_cells + 1)
    window = acc[r0:r1, c0:c1].astype("float64")
    if stream_mask is not None and stream_mask[r0:r1, c0:c1].any():
        window = np.where(stream_mask[r0:r1, c0:c1], window, -1)
    wr, wc = np.unravel_index(np.argmax(window), window.shape)
    return r0 + wr, c0 + wc


def snap_to_stream(acc, row, col, stream_mask, radius_cells=10):
    """Move a point to the NEAREST burned stream cell (ties go to the cell with more flow).

    Once streams are burned in, the crossing should sit on its own stream. Picking the cell
    with the most flow instead can jump downstream past a confluence, or onto a bigger stream
    nearby, and delineate the wrong watershed. Returns None if no stream cell is within reach.
    """
    rows, cols = acc.shape
    r0, r1 = max(0, row - radius_cells), min(rows, row + radius_cells + 1)
    c0, c1 = max(0, col - radius_cells), min(cols, col + radius_cells + 1)
    rr, cc = np.nonzero(stream_mask[r0:r1, c0:c1])
    if len(rr) == 0:
        return None
    rr, cc = rr + r0, cc + c0
    distance = np.hypot(rr - row, cc - col)
    best = np.lexsort((-acc[rr, cc], distance))[0]  # nearest first, then most flow
    return int(rr[best]), int(cc[best])


def catchment(filled, receivers, row, col):
    """Boolean grid of every cell that drains to (row, col).

    Processed from lowest to highest: a cell's downhill neighbour is always decided first,
    so a cell is inside exactly when the cell it drains to is inside.
    """
    rows, cols = filled.shape
    inside = np.zeros(rows * cols, dtype=bool)
    inside[row * cols + col] = True
    flat = filled.ravel()
    for i in np.argsort(np.nan_to_num(flat, nan=np.inf), kind="stable"):
        j = receivers[i]
        if j >= 0 and inside[j]:
            inside[i] = True
    return inside.reshape(rows, cols)


def mask_to_polygon(mask, transform):
    polys = [shape(geom) for geom, value in shapes(mask.astype("uint8"), mask=mask, transform=transform) if value == 1]
    return unary_union(polys)


# ---------- 6. comparison ----------

def compare(dem_shed, nldi_shed):
    """Area of each outline and how much they overlap (intersection over union, 1.0 = identical)."""
    inter = dem_shed.intersection(nldi_shed).area
    union = dem_shed.union(nldi_shed).area
    return {
        "dem_km2": dem_shed.area / 1e6,
        "nldi_km2": nldi_shed.area / 1e6,
        "area_ratio": dem_shed.area / nldi_shed.area if nldi_shed.area else float("nan"),
        "overlap_iou": inter / union if union else float("nan"),
    }


def load_nldi(comid, cache_dir=BASIN_CACHE):
    data = json.loads((cache_dir / f"{int(comid)}.geojson").read_text(encoding="utf-8"))
    geom = data["features"][0]["geometry"] if "features" in data else data
    return shape(transform_geom("EPSG:4326", UTM, geom))


def delineate(lon, lat, nldi_utm, flowlines_utm=(), buffer_m=1000, burn_depth=20.0, snap_cells=10, snap="flow"):
    """Delineate the watershed above (lon, lat) from 3DEP, using the NLDI outline (plus a buffer) to size the DEM.

    snap="flow" (default) moves the crossing to the burned stream cell with the most flow nearby:
    it finds where water actually runs in the DEM. snap="nearest" uses the closest burned cell,
    which fails where the 1:100,000-scale NHDPlus line runs beside the real valley floor, because
    water leaves the burned trench there and the nearest trench cell carries almost nothing.
    """
    box_deg = shape(transform_geom(UTM, "EPSG:4326", mapping(nldi_utm.buffer(buffer_m)))).bounds
    dem, transform = read_dem(box_deg)
    dem, streams = burn_streams(dem, transform, list(flowlines_utm), depth=burn_depth)
    filled = priority_flood_fill(dem)
    receivers = d8_receivers(filled)
    acc = flow_accumulation(filled, receivers)
    x, y = Transformer.from_crs("EPSG:4326", UTM, always_xy=True).transform(lon, lat)
    row0, col0 = rowcol(transform, x, y)
    mask = streams if streams.any() else None
    snapped = None
    if snap == "nearest" and mask is not None:
        snapped = snap_to_stream(acc, int(row0), int(col0), mask, radius_cells=snap_cells)
    row, col = snapped or snap_to_flow(acc, int(row0), int(col0), radius_cells=snap_cells, stream_mask=mask)
    shed = mask_to_polygon(catchment(filled, receivers, row, col), transform)
    lines = list(flowlines_utm)
    diagnostics = {
        # how far the crossing point sits from the nearest mapped stream line
        "nearest_stream_m": round(min(g.distance(Point(x, y)) for g in lines), 1) if lines else float("nan"),
        # how far snapping moved it, and whether it landed on a burned stream cell
        "snap_m": round(math.hypot(row - row0, col - col0) * CELL, 1),
        "snapped_on_stream": bool(streams[row, col]),
        "upstream_cells": int(acc[row, col]),
    }
    return shed, dem, transform, diagnostics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--top", type=int, default=5, help="how many of the top-ranked watersheds to delineate")
    parser.add_argument("--no-burn", action="store_true", help="skip stream burning, to see the digital-dam effect")
    parser.add_argument("--snap", choices=["flow", "nearest"], default="flow",
                        help="flow: most flow nearby (default); nearest: closest burned stream cell")
    args = parser.parse_args(argv)

    ranked = pd.read_csv(OUT / "coho_priority_impervious.csv").drop_duplicates("comid").head(args.top)
    rows, features = [], []
    for _, crossing in ranked.iterrows():
        start = time.perf_counter()
        nldi = load_nldi(crossing["comid"])
        lines = [] if args.no_burn else [
            shape(transform_geom("EPSG:4326", UTM, f["geometry"]))
            for f in upstream_flowlines(crossing["comid"])["features"]]
        shed, dem, _transform, diag = delineate(crossing["lon"], crossing["lat"], nldi, lines, snap=args.snap)
        result = {"stream": crossing["stream"], "comid": int(crossing["comid"]), "burned": not args.no_burn,
                  "snap": args.snap,
                  "stream_lines": len(lines), **compare(shed, nldi), **diag,
                  "dem_cells": int(np.isfinite(dem).sum()), "seconds": round(time.perf_counter() - start, 1)}
        rows.append(result)
        features.append({"type": "Feature", "properties": result,
                         "geometry": transform_geom(UTM, "EPSG:4326", mapping(shed))})
        print(f"  {result['stream']}: DEM {result['dem_km2']:.2f} km2 vs NLDI {result['nldi_km2']:.2f} km2, "
              f"overlap {result['overlap_iou']:.2f} | crossing {result['nearest_stream_m']} m from mapped stream, "
              f"snapped {result['snap_m']} m, on stream: {result['snapped_on_stream']}, "
              f"{result['upstream_cells'] * CELL * CELL / 1e6:.2f} km2 drains there ({result['seconds']} s)")
    table = pd.DataFrame(rows)
    suffix = ("_noburn" if args.no_burn else "") + ("_nearest" if args.snap == "nearest" else "")
    table.to_csv(OUT / f"terrain_vs_nldi{suffix}.csv", index=False)
    (OUT / f"terrain_watersheds{suffix}.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
    print(f"\nMedian overlap with NLDI: {table['overlap_iou'].median():.2f}; "
          f"median area ratio: {table['area_ratio'].median():.2f}")
    print(f"Wrote outputs/terrain_vs_nldi{suffix}.csv and outputs/terrain_watersheds{suffix}.geojson")


if __name__ == "__main__":
    main()
