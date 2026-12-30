"""Tests for the 41-year impervious cube, on tiny fake NLCD rasters with known answers."""

import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

import cloud_native as cn
import impervious_trend as it
from coho_basins import basin_pixels, impervious_summary

ALBERS = "EPSG:5070"
TILE_A = "aaaaaaaa-0000-0000-0000-000000000000"
TILE_B = "bbbbbbbb-0000-0000-0000-000000000000"
ORIGIN = (-2_010_000, 2_990_000)


def fake_year(folder, year, value, tile=TILE_A, size=10, origin=ORIGIN, nodata_cols=0):
    """A size x size raster where every valid pixel equals `value`; the first columns can be no data."""
    data = np.full((size, size), value, dtype="uint8")
    data[:, :nodata_cols] = 250
    path = folder / f"Annual_NLCD_FctImp_{year}_CU_C1V2_{tile}.tiff"
    with rasterio.open(path, "w", driver="GTiff", width=size, height=size, count=1, dtype="uint8",
                       crs=ALBERS, transform=from_origin(*origin, 30, 30), nodata=250) as dst:
        dst.write(data, 1)
    return path


@pytest.fixture
def catalog(tmp_path):
    """Three years for one tile (5%, 12%, 30% paved), cataloged in STAC."""
    paths = [fake_year(tmp_path, y, v) for y, v in [(1985, 5), (2005, 12), (2025, 30)]]
    cn.build_catalog(paths, tmp_path / "stac")
    return tmp_path / "stac" / "collection.json"


def inner_box(cols=(2, 6), rows=(2, 6)):
    """A box covering pixel columns/rows [start, stop) of the fake grid."""
    x0, y0 = ORIGIN
    return box(x0 + cols[0] * 30, y0 - rows[1] * 30, x0 + cols[1] * 30, y0 - rows[0] * 30)


def test_stac_assets_lists_every_year_with_absolute_paths(catalog):
    assets = it.stac_assets(catalog)
    assert assets["year"].tolist() == [1985, 2005, 2025]
    assert set(assets["tile"]) == {TILE_A}
    assert all(pd.Series(assets["href"]).map(lambda h: h.endswith(".tiff")))


def test_cube_is_lazy_and_stacks_years(catalog):
    cube = it.open_cube(it.stac_assets(catalog))
    assert cube.dims == ("year", "y", "x")
    assert cube["year"].values.tolist() == [1985, 2005, 2025]
    assert cube.chunks is not None, "the cube should be dask-backed, not loaded into memory"
    assert cube.rio.crs.to_epsg() == 5070


def test_zarr_round_trip_keeps_values_and_crs(catalog, tmp_path):
    cube = it.open_cube(it.stac_assets(catalog))
    store = tmp_path / "cube.zarr"
    assert it.write_zarr(cube, store) is True
    assert it.write_zarr(cube, store) is False  # existing stores are not overwritten
    back = it.open_zarr(store)
    np.testing.assert_array_equal(back.values, cube.values)
    assert back.rio.crs.to_epsg() == 5070


def test_mismatched_grids_are_an_error(tmp_path):
    paths = [fake_year(tmp_path, 1985, 5), fake_year(tmp_path, 1986, 5, size=12)]
    cn.build_catalog(paths, tmp_path / "stac")
    with pytest.raises(ValueError, match="different grid"):
        it.open_cube(it.stac_assets(tmp_path / "stac" / "collection.json"))


def test_watershed_trend_hand_computed(catalog):
    trend = it.watershed_trend(it.open_cube(it.stac_assets(catalog)), inner_box())
    assert trend["year"].tolist() == [1985, 2005, 2025]
    assert trend["mean_impervious"].tolist() == [5.0, 12.0, 30.0]
    assert trend["data_coverage"].tolist() == [1.0, 1.0, 1.0]


def test_no_data_pixels_are_left_out_and_lower_coverage(tmp_path):
    paths = [fake_year(tmp_path, 2025, 40, nodata_cols=4)]
    cn.build_catalog(paths, tmp_path / "stac")
    cube = it.open_cube(it.stac_assets(tmp_path / "stac" / "collection.json"))
    trend = it.watershed_trend(cube, inner_box(cols=(2, 6)))  # half the box is no data
    assert trend["mean_impervious"].iloc[0] == 40.0
    assert trend["data_coverage"].iloc[0] == 0.5


def test_matches_coho_basins_for_the_same_year(tmp_path):
    # a varied raster: the cube's mean must equal the single-year method used in coho_basins.py
    rng = np.random.default_rng(3)
    data = rng.integers(0, 101, (10, 10), dtype="uint8")
    data[0, :] = 250
    path = tmp_path / f"Annual_NLCD_FctImp_2025_CU_C1V2_{TILE_A}.tiff"
    with rasterio.open(path, "w", driver="GTiff", width=10, height=10, count=1, dtype="uint8",
                       crs=ALBERS, transform=from_origin(*ORIGIN, 30, 30), nodata=250) as dst:
        dst.write(data, 1)
    cn.build_catalog([path], tmp_path / "stac")
    cube = it.open_cube(it.stac_assets(tmp_path / "stac" / "collection.json"))
    shape = inner_box(cols=(1, 8), rows=(0, 7)).buffer(-5)  # stays inside pixel edges
    trend = it.watershed_trend(cube, shape)
    with rasterio.open(path) as src:
        values, _, _ = basin_pixels(src, shape.__geo_interface__)
    expected = impervious_summary(values)
    assert trend["mean_impervious"].iloc[0] == pytest.approx(expected["mean_impervious"])
    # coverage counts no-data pixels inside the outline: row 0 of the 7 rows inside is no data
    assert trend["data_coverage"].iloc[0] == pytest.approx(6 / 7)


def test_outline_outside_the_cube_returns_none(catalog):
    far = box(0, 0, 100, 100)
    assert it.watershed_trend(it.open_cube(it.stac_assets(catalog)), far) is None


def test_best_cube_picks_the_tile_with_data(tmp_path):
    a = [fake_year(tmp_path, 2025, 10, tile=TILE_A, nodata_cols=10)]  # all no data
    b = [fake_year(tmp_path, 2025, 20, tile=TILE_B)]
    cn.build_catalog(a + b, tmp_path / "stac")
    assets = it.stac_assets(tmp_path / "stac" / "collection.json")
    cubes = {t: it.open_cube(g) for t, g in assets.groupby("tile")}
    assert it.best_cube(cubes, inner_box()) == TILE_B


def test_summary_change_bands_and_threshold_years():
    trend = pd.DataFrame({
        "year": [1985, 1995, 2005, 2015, 2025],
        "mean_impervious": [6.0, 9.9, 10.0, 18.0, 26.5],
        "data_coverage": [1.0, 1.0, 0.98, 1.0, 1.0],
    })
    row = it.summarize(trend)
    assert (row["pct_first"], row["pct_last"], row["change_pts"]) == (6.0, 26.5, 20.5)
    assert row["band_first"] == "sensitive (<10%)"
    assert row["band_last"] == "non-supporting (25%+)"
    assert row["year_reached_10"] == 2005 and row["year_reached_25"] == 2025
    assert row["min_coverage"] == 0.98


def test_summary_when_a_threshold_is_never_reached():
    trend = pd.DataFrame({"year": [1985, 2025], "mean_impervious": [2.0, 4.0], "data_coverage": [1, 1]})
    row = it.summarize(trend)
    assert row["year_reached_10"] is None and row["year_reached_25"] is None


def test_main_end_to_end(tmp_path, monkeypatch, capsys):
    import geopandas as gpd

    paths = [fake_year(tmp_path, y, v) for y, v in [(1985, 5), (2005, 12), (2025, 30)]]
    monkeypatch.chdir(tmp_path)
    cn.build_catalog(paths, "cloud/stac")
    (tmp_path / "outputs").mkdir()
    pd.DataFrame({"comid": [11, 22], "stream": ["Busy Creek", "Quiet Creek"]}).to_csv(
        "outputs/coho_priority_impervious.csv", index=False)
    shapes = gpd.GeoDataFrame({"comid": [22, 11]}, geometry=[inner_box(), inner_box((0, 3), (0, 3))],
                              crs=ALBERS).to_crs("EPSG:4326")
    shapes.to_file("outputs/coho_basins.geojson", driver="GeoJSON")
    it.main([])
    change = pd.read_csv("outputs/impervious_change.csv")
    assert change["stream"].tolist() == ["Busy Creek", "Quiet Creek"]  # kept in priority order
    assert change["change_pts"].tolist() == [25.0, 25.0]
    assert (change["year_reached_25"] == 2025).all()
    trend = pd.read_csv("outputs/impervious_trend.csv")
    assert len(trend) == 6
    assert (tmp_path / "cloud" / "zarr").is_dir()
    printed = capsys.readouterr().out
    assert "Median change: +25.0" in printed
    assert "25%+ paved: 0 already by 1985, 2 crossed since, 0 still below" in printed


def test_best_cube_keeps_the_first_tile_on_a_tie(tmp_path):
    paths = [fake_year(tmp_path, 2025, 10, tile=TILE_A), fake_year(tmp_path, 2025, 20, tile=TILE_B)]
    cn.build_catalog(paths, tmp_path / "stac")
    assets = it.stac_assets(tmp_path / "stac" / "collection.json")
    cubes = {t: it.open_cube(g) for t, g in assets.groupby("tile")}
    assert it.best_cube(cubes, inner_box()) == TILE_A
