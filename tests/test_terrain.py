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


def dammed_valley():
    """The valley again, with a road embankment across it (row 12) whose lowest point is off to
    the side (column 3). Water overtops the side, not the culvert at the centre."""
    dem = valley()
    dem[12, 1:-1] = 200.0
    dem[12, 3] = 150.0
    return dem


def stream_line(transform, rows=21, col=10):
    """The mapped stream down the centre of the valley, as a line in map coordinates."""
    from rasterio.transform import xy
    from shapely.geometry import LineString
    return LineString([xy(transform, 1, col), xy(transform, rows - 2, col)])


def test_burn_lowers_only_cells_on_the_stream():
    transform = from_origin(0, 210, 10, 10)
    dem = dammed_valley()
    burned, mask = tr.burn_streams(dem, transform, [stream_line(transform)], depth=10)
    assert mask[12, 10] and mask[5, 10] and not mask[5, 3]
    assert burned[12, 10] == pytest.approx(dem[12, 10] - 10)
    assert np.array_equal(burned[~mask], dem[~mask])


def test_digital_dam_cuts_off_the_watershed_and_burning_restores_it():
    transform = from_origin(0, 210, 10, 10)
    dem = dammed_valley()
    below_dam = (14, 10)

    filled = tr.priority_flood_fill(dem)
    receivers = tr.d8_receivers(filled)
    unburned = tr.catchment(filled, receivers, *below_dam)
    assert unburned[1:12, :].sum() == 0  # the embankment blocks everything upstream

    burned, mask = tr.burn_streams(dem, transform, [stream_line(transform)], depth=150)
    filled = tr.priority_flood_fill(burned)
    receivers = tr.d8_receivers(filled)
    acc = tr.flow_accumulation(filled, receivers)
    row, col = tr.snap_to_flow(acc, *below_dam, radius_cells=2, stream_mask=mask)
    restored = tr.catchment(filled, receivers, row, col)
    assert restored[1:12, 1:-1].sum() >= 0.9 * 11 * 19  # the valley above the road drains through the culvert


def test_snap_prefers_stream_cells_over_a_busier_ditch():
    acc = np.zeros((9, 9))
    acc[4, 1] = 500  # roadside ditch with lots of flow
    acc[4, 6] = 100  # the real stream
    stream = np.zeros((9, 9), dtype=bool)
    stream[:, 6] = True
    assert tr.snap_to_flow(acc, 4, 4, radius_cells=4) == (4, 1)
    assert tr.snap_to_flow(acc, 4, 4, radius_cells=4, stream_mask=stream) == (4, 6)


def test_snap_to_stream_takes_the_nearest_stream_not_the_biggest():
    acc = np.zeros((11, 11))
    stream = np.zeros((11, 11), dtype=bool)
    stream[:, 4] = True   # the crossing's own small creek, 1 cell away
    acc[:, 4] = 50
    stream[:, 9] = True   # a bigger river 4 cells away
    acc[:, 9] = 5000
    assert tr.snap_to_stream(acc, 5, 5, stream, radius_cells=6) == (5, 4)


def test_snap_to_stream_breaks_ties_by_flow_and_reports_no_stream():
    acc = np.zeros((7, 7))
    stream = np.zeros((7, 7), dtype=bool)
    stream[2, 3] = stream[4, 3] = True  # two stream cells, both 1 cell from (3, 3)
    acc[2, 3], acc[4, 3] = 10, 80  # the downstream one carries more flow
    assert tr.snap_to_stream(acc, 3, 3, stream, radius_cells=2) == (4, 3)
    assert tr.snap_to_stream(acc, 3, 3, np.zeros((7, 7), dtype=bool)) is None
