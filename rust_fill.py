"""Compare the Rust pit filler (rust/pitfill) with the Python one in terrain.py: same answer, how much faster?

Build the Rust program once:
    cd rust/pitfill
    cargo build --release
    cd ../..

Then:
    python rust_fill.py                # made-up 500 x 500 terrain with pits
    python rust_fill.py --size 1500    # bigger made-up terrain
    python rust_fill.py --real         # real 3DEP elevation around the top-ranked coho crossing
"""

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

import terrain as tr

EXE = Path(__file__).parent / "rust" / "pitfill" / "target" / "release" / (
    "pitfill.exe" if sys.platform == "win32" else "pitfill")


def fill_with_rust(dem, epsilon=1e-4, exe=EXE):
    """Run the Rust pit filler on a 2-D array. Returns (filled array, seconds spent filling)."""
    dem = np.ascontiguousarray(dem, dtype="<f8")
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.bin", Path(tmp) / "out.bin"
        dem.tofile(src)
        run = subprocess.run([str(exe), str(src), str(dst), str(dem.shape[0]), str(dem.shape[1]), repr(epsilon)],
                             capture_output=True, text=True, check=True)
        filled = np.fromfile(dst, dtype="<f8").reshape(dem.shape)
    return filled, float(run.stdout.strip())


def made_up_terrain(size, seed=0):
    """A sloping surface with random bumps and pits, plus a few no-data cells along one edge."""
    rng = np.random.default_rng(seed)
    rows, cols = np.mgrid[0:size, 0:size]
    dem = 0.05 * rows + 0.02 * cols + rng.normal(0, 1.5, (size, size))
    dem[0, : size // 10] = np.nan
    return dem


def real_terrain():
    """The DEM (streams burned in) around the top-ranked crossing, as terrain.py builds it."""
    import pandas as pd
    from rasterio.warp import transform_geom
    from shapely.geometry import mapping, shape

    crossing = pd.read_csv(tr.OUT / "coho_priority_impervious.csv").iloc[0]
    nldi = tr.load_nldi(crossing["comid"])
    lines = [shape(transform_geom("EPSG:4326", tr.UTM, f["geometry"]))
             for f in tr.upstream_flowlines(crossing["comid"])["features"]]
    box = shape(transform_geom(tr.UTM, "EPSG:4326", mapping(nldi.buffer(1000)))).bounds
    dem, transform = tr.read_dem(box)
    dem, _ = tr.burn_streams(dem, transform, lines, depth=20.0)
    return dem, crossing["stream"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--size", type=int, default=500, help="rows and columns of the made-up terrain")
    parser.add_argument("--real", action="store_true", help="use real 3DEP elevation instead")
    args = parser.parse_args(argv)
    if not EXE.exists():
        sys.exit(f"Rust program not found at {EXE}. Build it first: cd rust/pitfill, then cargo build --release")

    if args.real:
        dem, label = real_terrain()
        label = f"3DEP around {label}"
    else:
        dem, label = made_up_terrain(args.size), "made-up terrain"
    print(f"{label}: {dem.shape[0]:,} x {dem.shape[1]:,} = {dem.size:,} cells")

    start = time.perf_counter()
    py = tr.priority_flood_fill(dem)
    py_s = time.perf_counter() - start
    rs, rs_s = fill_with_rust(dem)

    same_nodata = np.array_equal(np.isnan(py), np.isnan(rs))
    biggest_gap = float(np.nanmax(np.abs(py - rs)))
    print(f"  Python: {py_s:.2f} s")
    print(f"  Rust:   {rs_s:.3f} s  ({py_s / rs_s:.0f}x faster)")
    print(f"  Same no-data cells: {same_nodata}; biggest difference between the two answers: {biggest_gap:g} m")
    print(f"  Cells raised by filling: {int(np.nansum(py > dem)):,}")


if __name__ == "__main__":
    main()
