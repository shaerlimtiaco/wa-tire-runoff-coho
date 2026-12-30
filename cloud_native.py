"""Cloud-native copies of the NLCD impervious rasters: Cloud-Optimized GeoTIFFs and a STAC catalog.

Why: a normal GeoTIFF has to be downloaded whole before you can use it. A Cloud-Optimized
GeoTIFF (COG) is laid out in tiles with built-in overviews (zoomed-out copies), so a map
or a script can read just the piece it needs over the web. A STAC catalog is a set of small
JSON files that describe each raster (where, when, what), so people and tools can search them.

Run (from the repo folder):
    python cloud_native.py cog data\\nlcd data\\nlcd_north --out cloud\\cogs --years 2025
    python cloud_native.py stac cloud\\cogs --out cloud\\stac
    python cloud_native.py validate cloud\\stac\\collection.json
"""

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pystac
import rasterio
from pystac.extensions.projection import ProjectionExtension
from rasterio.warp import transform_bounds
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles

COLLECTION_ID = "nlcd-fctimp-puget-sound"
NLCD_NAME = re.compile(r"Annual_NLCD_(?P<product>[A-Za-z]+)_(?P<year>\d{4})_CU_C1V2_(?P<tile>[0-9a-f-]+)\.tiff?$")
NLCD_PAGE = "https://www.usgs.gov/centers/eros/science/annual-national-land-cover-database"


def parse_nlcd_name(path):
    """Pull the product, year and download id out of an NLCD file name.

    >>> parse_nlcd_name("Annual_NLCD_FctImp_2025_CU_C1V2_3a69c0b4-d754.tiff")["year"]
    2025
    """
    match = NLCD_NAME.search(Path(path).name)
    if not match:
        raise ValueError(f"not an Annual NLCD file name: {Path(path).name}")
    return {"product": match["product"], "year": int(match["year"]), "tile": match["tile"]}


def make_cog(src, dst):
    """Write a Cloud-Optimized GeoTIFF copy of `src` at `dst`.

    Overviews use nearest-neighbour resampling: averaging would blend NLCD's no-data codes
    (values above 100) into real percentages and invent pixels that don't exist.
    """
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    profile = cog_profiles.get("deflate")
    cog_translate(str(src), str(dst), profile, overview_resampling="nearest", quiet=True)
    return dst


def is_valid_cog(path):
    """Check a file really is a COG. Returns (valid, errors, warnings)."""
    return cog_validate(str(path))


def _year_range(year):
    start = datetime(year, 1, 1, tzinfo=UTC)
    end = datetime(year, 12, 31, 23, 59, 59, tzinfo=UTC)
    return start, end


def item_for_cog(path):
    """Describe one COG as a STAC Item: where it is, which year it covers, and how to read it."""
    path = Path(path)
    info = parse_nlcd_name(path)
    with rasterio.open(path) as src:
        west, south, east, north = transform_bounds(src.crs, "EPSG:4326", *src.bounds)
        shape = [src.height, src.width]
        transform = list(src.transform)[:6]
        native_bbox = list(src.bounds)
        wkt2 = src.crs.to_wkt()
        epsg = src.crs.to_epsg()
    start, end = _year_range(info["year"])
    item = pystac.Item(
        id=f"nlcd-{info['product'].lower()}-{info['year']}-{info['tile'][:8]}",
        geometry={
            "type": "Polygon",
            "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
        },
        bbox=[west, south, east, north],
        datetime=None,
        start_datetime=start,
        end_datetime=end,
        properties={"nlcd:product": info["product"], "nlcd:download_id": info["tile"]},
    )
    proj = ProjectionExtension.ext(item, add_if_missing=True)
    proj.code = f"EPSG:{epsg}" if epsg else None
    proj.wkt2 = wkt2
    proj.shape = shape
    proj.transform = transform
    proj.bbox = native_bbox
    item.add_asset(
        "data",
        pystac.Asset(
            href=str(Path(path).resolve()),  # absolute first, so the relative link is computed correctly
            media_type=pystac.MediaType.COG,
            roles=["data"],
            title="Fractional impervious surface (percent, 0-100; values above 100 are no data)",
        ),
    )
    return item


def build_catalog(cog_paths, out_dir):
    """Build a self-contained STAC Collection describing the COGs, saved under `out_dir`."""
    items = [item_for_cog(p) for p in sorted(cog_paths)]
    if not items:
        raise ValueError("no COGs to catalog")
    west = min(i.bbox[0] for i in items)
    south = min(i.bbox[1] for i in items)
    east = max(i.bbox[2] for i in items)
    north = max(i.bbox[3] for i in items)
    starts = [i.common_metadata.start_datetime for i in items]
    ends = [i.common_metadata.end_datetime for i in items]
    collection = pystac.Collection(
        id=COLLECTION_ID,
        title="Annual NLCD Fractional Impervious Surface, Puget Sound coho area",
        description=(
            "Cloud-Optimized GeoTIFF copies of USGS Annual NLCD Collection 1 Fractional Impervious Surface "
            "for the Puget Sound, Skagit and Whatcom areas used in the coho salmon tire-runoff analysis."
        ),
        extent=pystac.Extent(
            pystac.SpatialExtent([[west, south, east, north]]),
            pystac.TemporalExtent([[min(starts), max(ends)]]),
        ),
        license="other",
    )
    collection.add_link(pystac.Link("license", NLCD_PAGE, title="USGS Annual NLCD (public domain)"))
    collection.add_items(items)
    out_dir = Path(out_dir)
    collection.normalize_hrefs(str(out_dir))
    collection.make_all_asset_hrefs_relative()
    collection.save(catalog_type=pystac.CatalogType.SELF_CONTAINED)
    return collection


def validate_catalog(collection_path):
    """Check every object in a STAC catalog against the official STAC JSON schemas.

    Returns (number of objects checked, list of problems). Needs internet the first time,
    because pystac downloads the schemas from stacspec.org and caches them.
    """
    collection = pystac.read_file(str(collection_path))
    problems = []
    checked = 0
    for obj in [collection, *collection.get_items(recursive=True)]:
        try:
            obj.validate()
        except pystac.errors.STACValidationError as exc:
            problems.append(f"{obj.id}: {exc}")
        checked += 1
    return checked, problems


def summarize_catalog(collection_path):
    """Count items per year, so gaps in a time series are easy to spot."""
    collection = pystac.read_file(str(collection_path))
    years = {}
    for item in collection.get_items(recursive=True):
        year = item.common_metadata.start_datetime.year
        years[year] = years.get(year, 0) + 1
    return dict(sorted(years.items()))


def find_nlcd(folders, years=None):
    """List the NLCD rasters in `folders`, optionally only for some years.

    Only .tif and .tiff files count. GIS programs leave sidecar files next to rasters
    (for example "...tiff.aux.xml" with cached statistics), and those are skipped.
    """
    found = []
    for folder in folders:
        for path in sorted(Path(folder).glob("Annual_NLCD_*")):
            if path.suffix.lower() not in {".tif", ".tiff"} or not NLCD_NAME.search(path.name):
                continue
            if years is None or parse_nlcd_name(path)["year"] in years:
                found.append(path)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    cog = sub.add_parser("cog", help="convert NLCD GeoTIFFs to COGs")
    cog.add_argument("folders", nargs="+")
    cog.add_argument("--out", default="cloud/cogs")
    cog.add_argument("--years", nargs="*", type=int, help="only these years (default: all)")
    stac = sub.add_parser("stac", help="build a STAC catalog for a folder of COGs")
    stac.add_argument("folder")
    stac.add_argument("--out", default="cloud/stac")
    check = sub.add_parser("validate", help="check a STAC catalog against the official schemas")
    check.add_argument("collection", help="path to collection.json")
    args = parser.parse_args(argv)

    if args.command == "validate":
        per_year = summarize_catalog(args.collection)
        print(f"{sum(per_year.values())} item(s) across {len(per_year)} year(s): "
              f"{min(per_year)}-{max(per_year)}")
        missing = [y for y in range(min(per_year), max(per_year) + 1) if y not in per_year]
        print("Years missing:", missing or "none")
        checked, problems = validate_catalog(args.collection)
        print(f"Checked {checked} STAC object(s) against the official schemas: "
              f"{'all valid' if not problems else str(len(problems)) + ' problem(s)'}")
        for problem in problems[:10]:
            print("  ", problem)
        return

    if args.command == "cog":
        sources = find_nlcd(args.folders, set(args.years) if args.years else None)
        print(f"Converting {len(sources)} file(s) to COG...")
        for src in sources:
            dst = Path(args.out) / src.name.replace(".tiff", ".tif")
            if dst.exists() and is_valid_cog(dst)[0]:
                print(f"  {dst.name}: already a valid COG, skipped")
                continue
            make_cog(src, dst)
            valid, errors, _ = is_valid_cog(dst)
            mb_in, mb_out = src.stat().st_size / 1e6, dst.stat().st_size / 1e6
            print(f"  {dst.name}: {'valid COG' if valid else 'NOT VALID ' + '; '.join(errors)} "
                  f"({mb_in:.0f} MB -> {mb_out:.0f} MB)")
    else:
        cogs = sorted(Path(args.folder).glob("*.tif"))
        collection = build_catalog(cogs, args.out)
        items = list(collection.get_items())
        print(f"Wrote STAC collection '{collection.id}' with {len(items)} item(s) to {args.out}")
        print(json.dumps(collection.extent.to_dict(), indent=2))


if __name__ == "__main__":
    main()
