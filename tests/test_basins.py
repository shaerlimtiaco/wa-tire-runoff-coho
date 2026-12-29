"""Tests for coho_basins.py. No internet and no NLCD download: small fake rasters stand in."""

import json
import math

import numpy as np
import pandas as pd
import pytest

import coho_basins as cb


def crossings():
    return pd.DataFrame({
        "rid": ["005", "005", "167", "090", "405"],
        "stream": ["A Creek", "Big River", "C Creek", "D Creek", "E Creek"],
        "evidence": ["Documented now", "Documented now", "Documented now", "Modeled or presumed", "Documented now"],
        "size_check": ["ok", "ok", "ok", "ok", "creek too big"],
        "size_class": ["small (<10 sq mi)", "large (100+ sq mi)", "medium (10-100 sq mi)",
                       "small (<10 sq mi)", "small (<10 sq mi)"],
        "comid": [1, 2, 3, 4, 5],
        "aadt": [200000, 150000, 90000, 50000, 120000],
    })


def test_select_keeps_only_documented_checked_small_and_medium():
    chosen = cb.select_crossings(crossings())
    assert list(chosen["stream"]) == ["A Creek", "C Creek"]


def test_select_drops_crossings_whose_names_disagree():
    # e.g. Moxlie Creek matched to an NHDPlus segment named Budd Inlet
    c = crossings()
    c["name_status"] = ["names match", "names match", "different names", "names match", "names match"]
    assert list(cb.select_crossings(c)["stream"]) == ["A Creek"]


@pytest.mark.parametrize("outline, nhd, expected", [
    (1.36, 1.34, "ok"),                  # Juanita Creek: outline and NHDPlus agree
    (15780.0, 33.4, "outline too large"),  # Moxlie / Budd Inlet: a far bigger watershed came back
    (0.5, 10.0, "outline too small"),
    (20.0, 10.0, "ok"),                  # exactly twice as big is still allowed
    (None, 10.0, "unknown"),
    (5.0, 0.0, "unknown"),
])
def test_outline_check(outline, nhd, expected):
    assert cb.outline_check(outline, nhd) == expected


@pytest.mark.parametrize("value, band", [
    (0.0, "sensitive (<10%)"), (9.99, "sensitive (<10%)"), (10.0, "impacted (10-25%)"),
    (24.9, "impacted (10-25%)"), (25.0, "non-supporting (25%+)"), (80.0, "non-supporting (25%+)"),
    (float("nan"), "no data"), (None, "no data"),
])
def test_icm_band_edges(value, band):
    assert cb.icm_band(value) == band


def test_summary_ignores_nlcd_nodata_code():
    # 127 is NLCD's "no data"; it must not pull the average up
    s = cb.impervious_summary([0, 20, 40, 127, 127])
    assert s["mean_impervious"] == pytest.approx(20.0)
    assert s["valid_pixels"] == 3
    assert s["data_coverage"] == pytest.approx(0.6)


def test_summary_high_share_uses_50_percent_threshold():
    s = cb.impervious_summary([10, 49, 50, 100])
    assert s["pct_high_impervious"] == pytest.approx(50.0)


def test_summary_with_no_data_at_all():
    for values in ([], [127, 127]):
        s = cb.impervious_summary(values)
        assert math.isnan(s["mean_impervious"]) and s["valid_pixels"] == 0


def test_rank_puts_most_paved_band_first_then_traffic():
    c = pd.DataFrame({
        "stream": ["quiet paved", "busy paved", "busy natural", "no data"],
        "aadt": [50000, 200000, 250000, 300000],
        "icm_band": ["non-supporting (25%+)", "non-supporting (25%+)", "sensitive (<10%)", "no data"],
    })
    ranked = cb.rank_by_impervious(c)
    assert list(ranked["stream"]) == ["busy paved", "quiet paved", "busy natural"]
    assert list(ranked["rank_in_band"]) == [1, 2, 1]


def test_eo_toolkit_patch_areas_match_pixel_count(tmp_path):
    pytest.importorskip("eo_toolkit.postprocessing.features")
    from affine import Affine
    from rasterio.crs import CRS

    # 20 x 20 grid of 30 m pixels in NLCD's Albers projection, near Kent, WA
    band = np.zeros((20, 20), dtype="uint8")
    band[2:6, 2:8] = 80          # one paved patch: 4 x 6 = 24 pixels
    band[10:15, 12:15] = 55      # second patch: 5 x 3 = 15 pixels
    band[17, 17] = 40            # below 50%: not a patch
    band[0, 19] = 127            # no data: not a patch
    band = np.ma.masked_array(band, mask=np.zeros_like(band, dtype=bool))
    transform = Affine(30.0, 0, -2000000.0, 0, -30.0, 2970000.0)
    out = tmp_path / "patches.geojson"

    _summary, pixel_area = cb.patches_with_eo_toolkit(band, transform, CRS.from_epsg(5070), out)
    features = json.loads(out.read_text())["features"]

    assert len(features) == 2
    assert pixel_area == pytest.approx(39 * 900.0)
    eo_area = sum(f["properties"]["area_m2"] for f in features)
    assert eo_area == pytest.approx(pixel_area, rel=0.01)  # equal-area grid: within 1%


def test_masked_pixels_outside_the_watershed_are_not_patches(tmp_path):
    pytest.importorskip("eo_toolkit.postprocessing.features")
    from affine import Affine
    from rasterio.crs import CRS

    data = np.full((10, 10), 90, dtype="uint8")
    outside = np.zeros_like(data, dtype=bool)
    outside[:, 5:] = True  # right half is outside the watershed outline
    band = np.ma.masked_array(data, mask=outside)
    transform = Affine(30.0, 0, -2000000.0, 0, -30.0, 2970000.0)

    _, pixel_area = cb.patches_with_eo_toolkit(band, transform, CRS.from_epsg(5070), tmp_path / "p.geojson")
    assert pixel_area == pytest.approx(50 * 900.0)


def test_best_coverage_picks_the_raster_that_covers_the_watershed():
    south = cb.impervious_summary([127, 127, 127, 127])  # watershed is outside this download
    north = cb.impervious_summary([10, 20, 30, 40])
    index, best = cb.best_coverage([(0, south), (1, north)])
    assert index == 1
    assert best["mean_impervious"] == pytest.approx(25.0)


def test_best_coverage_with_no_overlap_anywhere():
    index, best = cb.best_coverage([(0, cb.impervious_summary([])), (1, cb.impervious_summary([127]))])
    assert index is None
    assert best["data_coverage"] == 0.0
