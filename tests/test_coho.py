"""Tests for the coho crossing rules. No internet needed: every test uses small
made-up data where we already know the right answer.

Run from the project folder with:  pytest -v
"""
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

import coho_crossings as cx
import coho_streamsize as ss
import coho_traffic as tr

STEP = 0.01 * 1609.344 / 111_195       # 0.01 mile in degrees of latitude


def route(rid, arms, lon=-122.4):
    return pd.DataFrame({"rid": rid, "arm": arms, "lon": lon,
                         "lat": 47.2 + np.asarray(arms) * 100 * STEP})


def lat(arm):
    return 47.2 + arm * 100 * STEP


def stream(name, use, dist, at_arm, lon=-122.4, llid=None):
    """An east-west stream crossing a north-south route at the given milepost."""
    return {"LLID": llid or name, "LLID_STRM_NAME": name, "USETYPE_DESC": use,
            "DISTTYPE_DESC": dist, "PHS_Priority_Ind": "Y",
            "geometry": LineString([(lon - 0.01, lat(at_arm)), (lon + 0.01, lat(at_arm))])}


def streams(*rows):
    import geopandas as gpd
    return gpd.GeoDataFrame(list(rows), crs=4326)


def run_crossings(pts, strm):
    lines, gpts = cx.build_route_lines(pts)
    return cx.merge_duplicates(cx.attach_arm(cx.find_crossings(lines, strm), gpts))


# ---------- finding crossings ----------

def test_a_gap_in_the_mileposts_breaks_the_road_line():
    arms = np.round(np.r_[np.arange(0, 1.0, 0.01), np.arange(2.0, 3.0, 0.01)], 2)
    lines, _ = cx.build_route_lines(route("005", arms))
    assert len(lines) == 2


def test_stream_crossing_the_road_is_found_at_the_right_milepost():
    out = run_crossings(route("005", np.round(np.arange(0, 1, 0.01), 2)),
                        streams(stream("Creek A", "Rearing", "Documented", 0.5)))
    assert len(out) == 1
    assert out["arm"].iloc[0] == pytest.approx(0.5, abs=0.01)


def test_no_crossing_where_the_stream_passes_through_a_gap():
    arms = np.round(np.r_[np.arange(0, 1.0, 0.01), np.arange(2.0, 3.0, 0.01)], 2)
    out = run_crossings(route("005", arms), streams(stream("Creek G", "Rearing", "Documented", 1.5)))
    assert len(out) == 0


def test_a_split_stream_counts_once_and_keeps_the_strongest_use():
    pts = route("005", np.round(np.arange(0, 1, 0.01), 2))
    strm = streams(stream("Creek B", "Presence", "Documented", 0.50, llid="B"),
                   stream("Creek B", "Spawning", "Documented", 0.51, llid="B"))
    out = run_crossings(pts, strm)
    assert len(out) == 1
    assert out["use"].iloc[0] == "Spawning"


def test_crossings_only_take_mileposts_from_their_own_route():
    # Two parallel routes 3 m apart (like a concurrent section). The stream crosses
    # route 005 halfway between two of its points, where route 090 happens to have a
    # point much closer. The 005 crossing must still get a 005 milepost (about 0.505).
    p005 = route("005", np.round(np.arange(0, 1, 0.01), 2))
    p090 = pd.DataFrame({"rid": "090", "arm": [7.00], "lon": [-122.4 + 3 / 75_000],
                         "lat": [lat(0.505)]})
    p090 = pd.concat([p090, p090.assign(arm=7.01, lat=lat(0.6))])
    out = run_crossings(pd.concat([p005, p090]),
                        streams(stream("Creek C", "Rearing", "Documented", 0.505)))
    arm_005 = out.loc[out["rid"] == "005", "arm"]
    assert len(arm_005) == 1
    assert arm_005.iloc[0] == pytest.approx(0.505, abs=0.01)


# ---------- traffic and evidence ----------

CROSS = pd.DataFrame({"rid": ["005", "005", "005"], "arm": [1.0, 5.0, 9.0],
                      "stream": ["A", "B", "C"],
                      "distribution": ["Documented", "Modeled", "Historic - Documented"],
                      "use": ["Rearing", "Spawning", "Presence"]})
SEG = pd.DataFrame({"rid": ["005", "005"], "begin": [0.0, 8.0], "end": [8.0, 10.0],
                    "aadt": [200000, 150000], "single_unit_share": [0.04, 0.04],
                    "combination_share": [0.06, 0.06], "speed_mph": [60, 60]})


def test_each_crossing_gets_its_own_segments_traffic():
    out = tr.add_traffic(CROSS, SEG)
    assert list(out["aadt"]) == [200000, 200000, 150000]
    assert out["truck_aadt"].iloc[0] == 20000


def test_evidence_tiers():
    out = tr.add_tiers(tr.add_traffic(CROSS, SEG))
    assert list(out["evidence"]) == ["Documented now", "Modeled or presumed", "Historic only"]


def test_ranking_uses_documented_crossings_only():
    out = tr.rank_priority(tr.add_tiers(tr.add_traffic(CROSS, SEG)))
    assert list(out["stream"]) == ["A"]


# ---------- stream size and name checks ----------

def test_creek_with_a_big_river_area_is_flagged():
    assert ss.size_check("Swam Creek", 986.5).startswith("check")


def test_river_delta_sloughs_are_flagged():
    assert ss.size_check("Union Slough", 1.6).startswith("check: slough")


def test_a_small_creek_with_a_small_area_is_ok():
    assert ss.size_check("Juanita Creek", 0.52) == "ok"


@pytest.mark.parametrize("wdfw, nhd, expected", [
    ("Juanita Creek", "Juanita Creek", "names match"),
    ("West Hylebos Creek", "Hylebos Creek", "names match"),
    ("Swam Creek", "Puyallup River", "different names"),
    ("Cold Canyon", " ", "NHD unnamed"),        # NHDPlus stores some blanks as one space
    ("Cold Canyon", None, "NHD unnamed"),
    ("Unnamed stream [123]", "Thornton Creek", "WDFW unnamed"),
])
def test_name_check(wdfw, nhd, expected):
    assert ss.name_status(wdfw, nhd) == expected


def test_reading_the_nhdplus_record():
    rec = {"features": [{"properties": {"TotDASqKm": "16.0", "gnis_name": " Juanita Creek "}}]}
    assert ss.fabric_area_km2(rec) == pytest.approx(16.0)
    assert ss.nhd_name_from(rec) == "Juanita Creek"
    assert ss.fabric_area_km2({"features": []}) is None


def test_stream_id_is_found_where_nldi_puts_it():
    assert ss.comid_from({"features": [{"properties": {"identifier": "", "comid": 24538226}}]}) == "24538226"
    assert ss.comid_from(None) is None


def test_basin_polygon_area_is_measured_correctly():
    # about 1.112 km north-south by 1.107 km east-west near 47.7 N
    sq = {"features": [{"type": "Feature", "properties": {}, "geometry": {"type": "Polygon",
          "coordinates": [[[-122.2, 47.7], [-122.18523, 47.7], [-122.18523, 47.71],
                           [-122.2, 47.71], [-122.2, 47.7]]]}}]}
    assert ss.polygon_area_km2(sq) == pytest.approx(1.231, rel=0.01)


def test_small_stream_ranking_keeps_only_checked_small_documented_streams():
    c = pd.DataFrame({
        "stream": ["Wapato Creek", "Big River", "Swam Creek", "Union Slough", "Mystery Creek", "Tiny Creek"],
        "evidence": ["Documented now"] * 5 + ["Modeled or presumed"],
        "aadt": [216000, 229000, 126000, 156000, 150000, 300000],
        "area_km2": [15.2, 2500, 2555, 4.1, 5.0, 2.0],
        "nhd_name": ["Wapato Creek", "Big River", "Puyallup River", "Union Slough", "Other Creek", "Tiny Creek"],
        "use": ["Rearing"] * 6,
    })
    c = ss.add_rank_columns(c)
    c["use_rank"] = 2
    out = ss.rank_small_streams(c)
    assert list(out["stream"]) == ["Wapato Creek"]   # big, mismatched, slough, wrong name, modeled: all out


# ---------- matching crossings to fish passage barriers ----------

import coho_barriers as cb

BARRIERS = pd.DataFrame({
    "site_num": ["1", "2", "3"], "rid": ["005", "005", "167"], "b_arm": [10.00, 20.00, np.nan],
    "b_lat": [47.10, 47.20, 47.30], "b_lon": [-122.30, -122.30, -122.20],
    "b_llid": ["111", "", "333"], "b_stream": ["A Cr", "unnamed", "C Cr"],
    "on_injunction": [True, False, True], "status": ["In design", "Not yet scheduled", "In design"],
    "gain_miles": [1.0, 0.5, 2.0], "Percent_Passable_Desc": ["0", "33", "0"],
})


def one_crossing(rid, arm, lat, lon, llid):
    return pd.DataFrame({"rid": [rid], "arm": [arm], "lat": [lat], "lon": [lon],
                         "llid": [llid], "stream": ["X"]})


def test_same_place_and_stream_id_is_a_confirmed_match():
    out = cb.match_barriers(one_crossing("005", 10.03, 47.10, -122.30, "111.0"), BARRIERS)
    assert out["match"].iloc[0].startswith("confirmed")
    assert out["site_num"].iloc[0] == "1"


def test_barrier_without_a_stream_id_is_only_a_likely_match():
    out = cb.match_barriers(one_crossing("005", 20.00, 47.2003, -122.30, "999"), BARRIERS)
    assert out["match"].iloc[0].startswith("likely")


def test_different_stream_ids_are_flagged_for_review():
    out = cb.match_barriers(one_crossing("005", 10.00, 47.10, -122.30, "222"), BARRIERS)
    assert out["match"].iloc[0].startswith("review")


def test_too_far_along_the_route_is_no_match():
    out = cb.match_barriers(one_crossing("005", 10.50, 47.10, -122.30, "111"), BARRIERS)
    assert out["match"].iloc[0] == "no barrier here"


def test_close_on_the_map_but_on_another_route_is_no_match():
    out = cb.match_barriers(one_crossing("090", 10.00, 47.10, -122.30, "111"), BARRIERS)
    assert out["match"].iloc[0] == "no barrier here"


def test_barrier_without_a_milepost_matches_only_when_very_close():
    near = cb.match_barriers(one_crossing("167", 5.0, 47.3005, -122.20, "333"), BARRIERS)   # ~56 m
    far = cb.match_barriers(one_crossing("167", 5.0, 47.3015, -122.20, "333"), BARRIERS)    # ~167 m
    assert near["match"].iloc[0].startswith("confirmed")
    assert far["match"].iloc[0] == "no barrier here"


def test_right_milepost_but_far_away_on_the_map_is_no_match():
    # Mileposts agree, but the points are about 330 m apart: likely a data error, not the same culvert.
    out = cb.match_barriers(one_crossing("005", 10.02, 47.103, -122.30, "111"), BARRIERS)
    assert out["match"].iloc[0] == "no barrier here"
