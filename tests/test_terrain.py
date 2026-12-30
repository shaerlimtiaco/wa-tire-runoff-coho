"""Tests for the terrain steps on small made-up elevation grids (no downloads)."""

import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

import terrain as tr


def valley(rows=21, cols=21):
    """A V-shaped valley that slopes south: the lowest cell is the middle of the bottom edge,
    and high ridges on the other three edges keep all water inside until that outlet."""
    r, c = np.mgrid[0:rows, 0:cols]
    dem = 100.0 - r * 1.0 + np.abs(c - cols // 2) * 2.0
    dem[:, 0] = dem[:, -1] = 500.0
    dem[0, :] = 500.0
    dem[-1, :] = 500.0
    dem[-1, cols // 2] = 0.0  # the one outlet
    return dem


def test_tile_names_cover_a_box_crossing_tiles():
    assert tr.tile_names(-122.4, 47.2, -122.3, 47.3) == ["n48w123"]
    assert tr.tile_names(-122.1, 46.9, -121.9, 47.1) == ["n47w123", "n47w122", "n48w123", "n48w122"]


def test_tile_url_points_at_the_public_3dep_bucket():
    assert tr.tile_url("n48w123").endswith("/13/TIFF/current/n48w123/USGS_13_n48w123.tif")
    assert tr.tile_url("n48w123").startswith("https://prd-tnm.s3.amazonaws.com/")


def test_fill_removes_a_pit():
    dem = valley()
    dem[10, 10] = 50.0  # a pit far below its neighbours
    filled = tr.priority_flood_fill(dem)
    neighbours = [filled[10 + dr, 10 + dc] for dr, dc in tr.NEIGHBOURS]
    assert filled[10, 10] > min(neighbours)  # can now drain somewhere
    assert np.all(filled >= dem - 1e-9)  # filling only raises, never lowers


def test_fill_gives_flats_a_way_out():
    dem = np.full((7, 7), 10.0)
    dem[0, :] = dem[-1, :] = dem[:, 0] = dem[:, -1] = 20.0
    dem[-1, 3] = 5.0
    filled = tr.priority_flood_fill(dem)
    receivers = tr.d8_receivers(filled)
    interior = [r * 7 + c for r in range(1, 6) for c in range(1, 6)]
    assert all(receivers[i] >= 0 for i in interior)  # no interior cell is stuck


def test_receivers_always_point_downhill():
    filled = tr.priority_flood_fill(valley())
    receivers = tr.d8_receivers(filled)
    flat = filled.ravel()
    has = receivers >= 0
    assert np.all(flat[receivers[has]] < flat[has])


def test_all_valley_flow_reaches_the_outlet():
    filled = tr.priority_flood_fill(valley())
    acc = tr.flow_accumulation(filled, tr.d8_receivers(filled))
    interior_cells = 19 * 19
    assert acc[-1, 10] >= interior_cells  # outlet collects the whole valley


def test_catchment_of_outlet_is_the_valley_and_snapping_finds_the_stream():
    filled = tr.priority_flood_fill(valley())
    receivers = tr.d8_receivers(filled)
    acc = tr.flow_accumulation(filled, receivers)
    row, col = tr.snap_to_flow(acc, 18, 7, radius_cells=4)  # start a little off the channel
    assert col == 10  # snapped onto the valley floor
    shed = tr.catchment(filled, receivers, row, col)
    assert shed[row, col]
    assert shed[1:row, 1:-1].sum() > 0
    assert not shed[row + 1:, :].any()  # nothing downstream of the point is included


def test_mask_to_polygon_has_the_right_area():
    mask = np.zeros((10, 10), dtype=bool)
    mask[2:5, 3:7] = True  # 3 x 4 cells
    poly = tr.mask_to_polygon(mask, from_origin(500000, 5200000, 10, 10))
    assert poly.area == pytest.approx(12 * 100)


def test_compare_identical_and_half_overlap():
    a = box(0, 0, 1000, 1000)
    same = tr.compare(a, a)
    assert same["overlap_iou"] == pytest.approx(1.0) and same["area_ratio"] == pytest.approx(1.0)
    half = tr.compare(box(0, 0, 1000, 500), a)
    assert half["area_ratio"] == pytest.approx(0.5)
    assert half["overlap_iou"] == pytest.approx(0.5)
