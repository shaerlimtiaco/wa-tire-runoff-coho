"""Tire chemicals and salmon, Lesson 2: where do state highways cross coho streams?

  1. Build each highway as a line from WSDOT's route points (one point every
     0.01 mile, each with its ARM milepost). Where the mileposts jump, the
     line is broken so we never draw a fake road across a gap.
  2. Download WDFW's coho stream lines (layer 6 of SWIFD). Each piece of
     stream says HOW coho use it (spawning, rearing, migration) and HOW WE
     KNOW (documented, presumed, ...).
  3. Intersect the two sets of lines. Every spot where a highway line crosses
     a coho stream line is a crossing. Each crossing gets the ARM of the
     nearest route point, so Lesson 3 can look up its traffic.

Downloads are cached in data/ so a re-run is fast. Run it in your
wa-tire-runoff-coho folder, in the base environment (it needs geopandas).
"""
import os

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.geometry import LineString

SEGMENTS = "../wa-highway-lrs/outputs/speed_traffic_segments.csv"
ROUTE_POINTS = ("https://data.wsdot.wa.gov/arcgis/rest/services/Shared/"
                "AllStateRoutePoints/FeatureServer/0/query")
COHO = ("https://geodataservices.wdfw.wa.gov/arcgis/rest/services/"
        "FP_Projects/SWIFD/MapServer/6/query")
WORK_CRS = 2927        # WA State Plane South (feet): WDFW's own coordinate system
GAP_MI = 0.05          # mileposts jumping more than this = a break in the road line
SNAP_FT = 100          # a crossing must be within 100 ft of a route point to get its ARM
SAME_CROSSING_MI = 0.05  # one stream crossing the same route twice this close = one crossing


# ---------- downloads (cached) ----------

def download_route_points(routes):
    path = "data/route_points.csv"
    if os.path.exists(path):
        return pd.read_csv(path, dtype={"rid": str})
    rows = []
    for r in routes:
        offset = 0
        while True:
            page = requests.get(ROUTE_POINTS, params={
                "where": f"RouteID='{r}' AND Direction='i'",
                "outFields": "RouteID,ARM,Longitude,Latitude", "returnGeometry": "false",
                "orderByFields": "ARM", "resultOffset": offset, "resultRecordCount": 2000,
                "f": "json"}, timeout=120).json()
            if "error" in page:
                raise SystemExit(f"WSDOT error for route {r}: {page['error']}")
            feats = page.get("features", [])
            rows += [f["attributes"] for f in feats]
            if not page.get("exceededTransferLimit") or not feats:
                break
            offset += len(feats)
        print(f"  route {r}: {sum(1 for x in rows if x['RouteID'] == r):,} points")
    pts = pd.DataFrame(rows).rename(columns={"RouteID": "rid", "ARM": "arm",
                                             "Longitude": "lon", "Latitude": "lat"})
    pts.to_csv(path, index=False)
    return pts


def download_coho():
    path = "data/coho_streams.geojson"
    if os.path.exists(path):
        return gpd.read_file(path)
    ids = requests.get(COHO, params={"where": "1=1", "returnIdsOnly": "true", "f": "json"},
                       timeout=120).json()["objectIds"]
    feats = []
    for i in range(0, len(ids), 500):
        chunk = ",".join(map(str, ids[i:i + 500]))
        page = requests.post(COHO, data={
            "objectIds": chunk, "outFields": "LLID,LLID_STRM_NAME,DISTTYPE_DESC,"
            "USETYPE_DESC,PHS_Priority_Ind", "outSR": 4326,
            "maxAllowableOffset": 0.00003,   # simplify to about 3 m: crossings barely move
            "f": "geojson"}, timeout=300).json()
        if "error" in page:
            raise SystemExit(f"WDFW error: {page['error']}")
        feats += page["features"]
        print(f"  coho streams: {len(feats):,} of {len(ids):,}", end="\r")
    print()
    gdf = gpd.GeoDataFrame.from_features(feats, crs=4326)
    gdf.to_file(path, driver="GeoJSON")
    return gdf


# ---------- geometry (no internet; these are what the tests check) ----------

def build_route_lines(pts, gap_mi=GAP_MI):
    """One line per unbroken run of route points, in milepost order."""
    gpts = gpd.GeoDataFrame(pts, geometry=gpd.points_from_xy(pts["lon"], pts["lat"]),
                            crs=4326).to_crs(WORK_CRS)
    lines = []
    for rid, g in gpts.sort_values(["rid", "arm"]).groupby("rid"):
        run = np.cumsum(g["arm"].diff().fillna(0) > gap_mi)
        for _, part in g.groupby(run):
            if len(part) >= 2:
                lines.append({"rid": rid, "arm_from": part["arm"].iloc[0],
                              "arm_to": part["arm"].iloc[-1],
                              "geometry": LineString(part.geometry.tolist())})
    return gpd.GeoDataFrame(lines, crs=WORK_CRS), gpts


def find_crossings(route_lines, streams):
    """Points where a route line crosses a coho stream line."""
    streams = streams.to_crs(WORK_CRS)
    pairs = gpd.sjoin(route_lines, streams, predicate="intersects", how="inner")
    rows = []
    for _, p in pairs.iterrows():
        s = streams.loc[p["index_right"]]
        hit = p.geometry.intersection(s.geometry)
        for part in getattr(hit, "geoms", [hit]):
            if part.geom_type == "Point":
                pt = part
            elif not part.is_empty:          # stream runs along the road: use its middle
                pt = part.interpolate(0.5, normalized=True)
            else:
                continue
            rows.append({"rid": p["rid"], "llid": s["LLID"], "stream": s["LLID_STRM_NAME"],
                         "distribution": s["DISTTYPE_DESC"], "use": s["USETYPE_DESC"],
                         "phs_priority": s["PHS_Priority_Ind"], "geometry": pt})
    if not rows:   # no crossings at all: return an empty table with the right columns
        cols = ["rid", "llid", "stream", "distribution", "use", "phs_priority"]
        return gpd.GeoDataFrame(pd.DataFrame(columns=cols), geometry=gpd.GeoSeries([], crs=WORK_CRS))
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=WORK_CRS)


def attach_arm(crossings, gpts, snap_ft=SNAP_FT):
    """Give each crossing the ARM of the nearest point on the SAME route."""
    out = []
    for rid, c in crossings.groupby("rid"):
        near = gpd.sjoin_nearest(c, gpts[gpts["rid"] == rid][["arm", "geometry"]],
                                 how="left", max_distance=snap_ft, distance_col="snap_ft")
        out.append(near.drop(columns="index_right"))
    if not out:
        return crossings.assign(arm=pd.Series(dtype=float), snap_ft=pd.Series(dtype=float))
    return pd.concat(out).dropna(subset=["arm"])


def merge_duplicates(crossings, same_mi=SAME_CROSSING_MI):
    """A stream that wiggles across a road (or is split into pieces) can hit the
    same route several times in a few feet. Keep one crossing per stream, route
    and spot. If the pieces disagree, keep the strongest evidence of coho use."""
    rank = {"Spawning": 3, "Rearing": 2, "Migration": 1}
    if crossings.empty:
        return crossings
    c = crossings.copy()
    c["use_rank"] = c["use"].map(rank).fillna(0)
    c = c.sort_values(["rid", "llid", "arm"])
    c["group"] = (c.groupby(["rid", "llid"])["arm"].diff().fillna(np.inf) > same_mi).cumsum()
    best = (c.sort_values("use_rank", ascending=False)
             .drop_duplicates("group").sort_values(["rid", "arm"]))
    return best.drop(columns=["use_rank", "group"])


def main():
    os.makedirs("data", exist_ok=True)
    seg = pd.read_csv(SEGMENTS, dtype={"rid": str})
    routes = sorted(seg["rid"].unique())

    print("Downloading route points (first run only)...")
    pts = download_route_points(routes)
    print("Downloading coho streams (first run only)...")
    coho = download_coho()

    lines, gpts = build_route_lines(pts)
    raw = find_crossings(lines, coho)
    crossings = merge_duplicates(attach_arm(raw, gpts))
    out = crossings.to_crs(4326)
    out["lon"], out["lat"] = out.geometry.x.round(6), out.geometry.y.round(6)
    out.drop(columns="geometry").to_csv("outputs/coho_crossings.csv", index=False)

    print(f"\nRoute lines: {len(lines)} pieces on {lines['rid'].nunique()} routes, "
          f"{(lines['arm_to'] - lines['arm_from']).sum():,.1f} miles")
    print(f"Coho stream pieces: {len(coho):,}")
    print(f"Raw intersections: {len(raw):,} | after snapping to a milepost and merging "
          f"duplicates: {len(crossings):,} crossings")
    print(f"Snap distance to the nearest route point: median {crossings['snap_ft'].median():.0f} ft, "
          f"max {crossings['snap_ft'].max():.0f} ft\n")
    print("How coho use the streams at these crossings:")
    print(crossings["use"].value_counts(dropna=False).to_string(), "\n")
    print("How we know coho are there:")
    print(crossings["distribution"].value_counts(dropna=False).to_string(), "\n")
    print("Crossings per route (top 10):")
    print(crossings["rid"].value_counts().head(10).to_string())
    print("\nSaved: outputs/coho_crossings.csv")


if __name__ == "__main__":
    main()
