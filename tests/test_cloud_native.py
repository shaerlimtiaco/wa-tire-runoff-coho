"""Tests for the COG and STAC step. They make small fake NLCD rasters, so no downloads are needed."""

import json
from pathlib import Path

import numpy as np
import pystac
import pytest
import rasterio
from rasterio.transform import from_origin

import cloud_native as cn

ALBERS = "EPSG:5070"  # NAD83 / Conus Albers, close to NLCD's own projection


def fake_nlcd(folder, year, tile="3a69c0b4-d754-4656-a321-0f1e6be9deee", size=600):
    """A small NLCD-like raster near Tacoma: values 0-100 plus a strip of no-data (250)."""
    path = folder / f"Annual_NLCD_FctImp_{year}_CU_C1V2_{tile}.tiff"
    data = np.tile(np.arange(size, dtype="uint8") % 101, (size, 1))
    data[:, :20] = 250
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=1, dtype="uint8",
        crs=ALBERS, transform=from_origin(-2_010_000, 2_990_000, 30, 30), nodata=250,
    ) as dst:
        dst.write(data, 1)
    return path


def test_parse_nlcd_name():
    info = cn.parse_nlcd_name("data/nlcd/Annual_NLCD_FctImp_1988_CU_C1V2_761f2f3e-2758-4912.tiff")
    assert info == {"product": "FctImp", "year": 1988, "tile": "761f2f3e-2758-4912"}


def test_parse_rejects_other_files():
    with pytest.raises(ValueError):
        cn.parse_nlcd_name("coho_basins.geojson")


def test_make_cog_is_valid_and_keeps_values(tmp_path):
    src = fake_nlcd(tmp_path, 2025)
    dst = cn.make_cog(src, tmp_path / "cogs" / "out.tif")
    valid, errors, _ = cn.is_valid_cog(dst)
    assert valid, errors
    with rasterio.open(src) as a, rasterio.open(dst) as b:
        assert b.nodata == 250
        assert b.crs == a.crs
        assert np.array_equal(a.read(1), b.read(1))  # lossless: no pixel changed
        assert b.overviews(1), "a COG should carry overviews"


def test_overviews_never_invent_values(tmp_path):
    # nearest-neighbour overviews may only contain values that exist in the source
    src = fake_nlcd(tmp_path, 2025)
    dst = cn.make_cog(src, tmp_path / "out.tif")
    with rasterio.open(dst) as b:
        factor = b.overviews(1)[0]
        small = b.read(1, out_shape=(b.height // factor, b.width // factor))
    allowed = set(range(101)) | {250}
    assert set(np.unique(small)) <= allowed


def test_plain_geotiff_is_not_a_cog(tmp_path):
    valid, _, _ = cn.is_valid_cog(fake_nlcd(tmp_path, 2025, size=1100))
    assert not valid


def test_item_has_wgs84_bbox_year_range_and_projection(tmp_path):
    cog = cn.make_cog(fake_nlcd(tmp_path, 2025), tmp_path / "Annual_NLCD_FctImp_2025_CU_C1V2_3a69c0b4.tif")
    item = cn.item_for_cog(cog)
    west, south, east, north = item.bbox
    assert -180 <= west < east <= 180 and -90 <= south < north <= 90  # degrees, not metres
    assert item.common_metadata.start_datetime.year == 2025
    assert item.common_metadata.end_datetime.year == 2025
    assert item.properties["proj:code"] == "EPSG:5070"
    assert item.properties["proj:shape"] == [600, 600]
    assert item.assets["data"].media_type == "image/tiff; application=geotiff; profile=cloud-optimized"


def test_catalog_covers_all_years_with_relative_links(tmp_path):
    cogs = []
    for year in (1985, 2025):
        src = fake_nlcd(tmp_path, year)
        cogs.append(cn.make_cog(src, tmp_path / "cogs" / src.name.replace(".tiff", ".tif")))
    collection = cn.build_catalog(cogs, tmp_path / "stac")
    items = list(collection.get_items())
    assert len(items) == 2
    interval = collection.extent.temporal.intervals[0]
    assert interval[0].year == 1985 and interval[1].year == 2025

    saved = json.loads((tmp_path / "stac" / "collection.json").read_text())
    assert saved["id"] == cn.COLLECTION_ID
    item_json = json.loads(next((tmp_path / "stac").rglob("nlcd-*.json")).read_text())
    href = item_json["assets"]["data"]["href"]
    assert not href.startswith("/") and ":" not in href  # relative, so the catalog can move
    assert (next((tmp_path / "stac").rglob("nlcd-*.json")).parent / href).resolve().exists()


def test_find_nlcd_skips_sidecar_files_and_filters_years(tmp_path):
    keep = fake_nlcd(tmp_path, 2025)
    fake_nlcd(tmp_path, 1985)
    (tmp_path / (keep.name + ".aux.xml")).write_text("<PAMDataset/>")  # sidecar a GIS program leaves behind
    (tmp_path / "Annual_NLCD_FctImp_2025_notes.txt").write_text("not a raster")
    assert cn.find_nlcd([tmp_path]) == sorted(tmp_path.glob("Annual_NLCD_FctImp_*_CU_C1V2_*.tiff"))
    assert cn.find_nlcd([tmp_path], years={2025}) == [keep]


def test_summarize_catalog_counts_items_per_year(tmp_path):
    cogs = []
    for year, tile in ((1985, "aaaa1111"), (1985, "bbbb2222"), (1990, "aaaa1111")):
        src = fake_nlcd(tmp_path, year, tile=tile)
        cogs.append(cn.make_cog(src, tmp_path / "cogs" / src.name.replace(".tiff", ".tif")))
    cn.build_catalog(cogs, tmp_path / "stac")
    assert cn.summarize_catalog(tmp_path / "stac" / "collection.json") == {1985: 2, 1990: 1}


def test_validate_reports_schema_problems(tmp_path, monkeypatch):
    src = fake_nlcd(tmp_path, 2025)
    cog = cn.make_cog(src, tmp_path / "cogs" / src.name.replace(".tiff", ".tif"))
    cn.build_catalog([cog], tmp_path / "stac")

    # offline stand-in for the schema check: fail one item, pass the collection
    def fake_validate(self, *args, **kwargs):
        if isinstance(self, cn.pystac.Item):
            raise cn.pystac.errors.STACValidationError("bad bbox")
        return []

    monkeypatch.setattr(cn.pystac.STACObject, "validate", fake_validate)
    checked, problems = cn.validate_catalog(tmp_path / "stac" / "collection.json")
    assert checked == 2
    assert len(problems) == 1 and "bad bbox" in problems[0]


def test_asset_links_work_when_built_from_relative_paths(tmp_path, monkeypatch):
    # the command line passes relative paths like cloud\cogs; links must still point at the files
    (tmp_path / "cloud" / "cogs").mkdir(parents=True)
    fake_nlcd(tmp_path / "cloud" / "cogs", 2025)
    monkeypatch.chdir(tmp_path)
    cogs = sorted(Path("cloud/cogs").glob("*.tiff"))
    cn.build_catalog(cogs, Path("cloud/stac"))
    collection = pystac.Collection.from_file(str(tmp_path / "cloud" / "stac" / "collection.json"))
    for item in collection.get_items(recursive=True):
        assert Path(item.assets["data"].get_absolute_href()).exists()
