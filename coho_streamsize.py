"""Tire chemicals and salmon, Lesson 4: how big is each stream at the crossing?

Lesson 3 ranked crossings by traffic alone, which put big rivers at the top.
But a big river dilutes road runoff far more than a small creek. So we need
each stream's size. Hydrologists measure that as DRAINAGE AREA: how much land
drains to that point.

  1. Ask USGS's Network-Linked Data Index (NLDI) which national stream line
     (NHDPlus version 2, identified by a "COMID") each crossing sits on.
  2. Ask NLDI for that stream's total upstream drainage area.
  3. New ranking: vehicles per day / square miles of watershed. Lots of
     traffic over a small stream ranks high; the same traffic over a big
     river ranks low.

A caution built into the output: NHDPlus version 2 is mapped at 1:100,000,
so some tiny creeks are missing from it. A crossing on a missing creek gets
matched to the nearest stream that IS mapped, which might be a much bigger
one. The script flags names that don't fit their size (a "Creek" draining
hundreds of square miles, a "River" draining almost nothing) so we can check
them by hand.

Answers are cached in data/nldi_cache.json, so if the run stops you can
start it again and it picks up where it left off.
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests

CROSSINGS = "outputs/coho_crossings_traffic.csv"
NLDI = "https://api.water.usgs.gov/nldi/linked-data"
CACHE = "data/nldi_cache.json"            # crossing -> stream ID (COMID)
AREA_CACHE = "data/nldi_area_cache.json"   # stream ID -> drainage area
FABRIC = ("https://api.water.usgs.gov/fabric/pygeoapi/collections/"
          "nhdflowline_network/items")
KM2_PER_MI2 = 2.589988
WORKERS = 6            # ask USGS about 6 crossings at a time instead of 1
SIZE_BINS = [0, 10, 100, 10**7]
SIZE_LABELS = ["small (<10 sq mi)", "medium (10-100 sq mi)", "large (100+ sq mi)"]


# ---------- reading NLDI answers (no internet; tested) ----------

def comid_from(geojson):
    """The COMID in an NLDI answer, wherever it is stored."""
    for f in (geojson or {}).get("features", []):
        props = f.get("properties", {})
        for key in ("comid", "identifier", "nhdplus_comid"):
            if props.get(key) not in (None, ""):
                return str(props[key])
    return None


def basin_area_km2(chars):
    """Total upstream basin area (km2) from an NLDI 'tot' characteristics answer."""
    for c in (chars or {}).get("characteristics", []):
        if "BASIN_AREA" in str(c.get("characteristic_id", "")).upper():
            try:
                return float(c["characteristic_value"])
            except (TypeError, ValueError):
                return None
    return None


def fabric_area_km2(geojson):
    """Total drainage area (km2) from a USGS 'fabric' NHDPlus flowline record."""
    for f in (geojson or {}).get("features", []):
        for key, value in f.get("properties", {}).items():
            if key.lower() == "totdasqkm" and value not in (None, ""):
                try:
                    return float(value)
                except (TypeError, ValueError):
                    return None
    return None


def nhd_name_from(geojson):
    """The stream name NHDPlus gives this stream line (blank if unnamed)."""
    for f in (geojson or {}).get("features", []):
        for key, value in f.get("properties", {}).items():
            if key.lower() in ("gnis_name", "gnisname") and value:
                return str(value).strip()
    return ""


GENERIC = {"creek", "river", "slough", "stream", "brook", "cr", "the", "of"}


def name_core(name):
    words = "".join(ch if ch.isalnum() else " " for ch in str(name).lower()).split()
    return " ".join(w for w in words if w not in GENERIC)


def name_status(wdfw_name, nhd_name):
    """Do WDFW's stream name and NHDPlus's stream name agree?"""
    nhd_name = "" if nhd_name is None or pd.isna(nhd_name) else str(nhd_name).strip()
    if not nhd_name:     # NHDPlus stores some missing names as a single space
        return "NHD unnamed"
    if str(wdfw_name).lower().startswith("unnamed"):
        return "WDFW unnamed"
    a, b = name_core(wdfw_name), name_core(nhd_name)
    if a and b and (a == b or a in b or b in a):
        return "names match"
    return "different names"


def polygon_area_km2(geojson):
    """Area (km2) of a basin polygon, measured in an equal-area projection."""
    feats = (geojson or {}).get("features", [])
    if not feats:
        return None
    import geopandas as gpd
    basin = gpd.GeoDataFrame.from_features(feats, crs=4326).to_crs(5070)  # USA equal-area
    return float(basin.area.sum() / 1e6)


def size_check(name, area_mi2):
    """Flag names that don't match their drainage area; these need a look."""
    if area_mi2 is None or pd.isna(area_mi2):
        return "no area"
    n = str(name).lower()
    if "slough" in n:
        return "check: slough (river delta channel)"
    if "creek" in n and area_mi2 > 200:
        return "check: creek with a big-river area"
    if "river" in n and area_mi2 < 5:
        return "check: river with a tiny area"
    return "ok"


def add_rank_columns(c):
    c = c.copy()
    c["area_mi2"] = c["area_km2"] / KM2_PER_MI2
    c["size_class"] = pd.cut(c["area_mi2"], SIZE_BINS, labels=SIZE_LABELS, right=False)
    c["vehicles_per_mi2"] = c["aadt"] / c["area_mi2"].clip(lower=0.1)   # avoid dividing by ~0
    c["size_check"] = [size_check(n, a) for n, a in zip(c["stream"], c["area_mi2"])]
    c["name_status"] = [name_status(w, n) for w, n in zip(c["stream"], c["nhd_name"].fillna(""))]
    return c


def rank_small_streams(c):
    """Documented coho, small streams (<10 sq mi), sizes and names that check out,
    ranked by traffic. Ranking by traffic WITHIN the small class is steadier than
    dividing by area: a tiny area that's slightly wrong (0.4 vs 0.8 sq mi) would
    double a ratio, but it doesn't change which class the stream is in."""
    keep = ((c["evidence"] == "Documented now") & (c["area_mi2"] < 10)
            & (c["size_check"] == "ok") & (c["name_status"] != "different names"))
    return c[keep].sort_values(["aadt", "use_rank"], ascending=False).reset_index(drop=True)


# ---------- talking to NLDI (cached) ----------

def load_cache(path=CACHE):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def save_cache(cache, path=CACHE):
    with open(path, "w") as f:
        json.dump(cache, f)


def nldi_get(url, params=None):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    return None


def look_up(lon, lat, cache):
    """Stream ID (COMID) for one crossing."""
    key = f"{lon:.6f},{lat:.6f}"
    if cache.get(key, {}).get("comid"):
        return cache[key]
    point = f"POINT({lon} {lat})"
    # hydrolocation snaps to the NEAREST mapped stream line; position (the
    # backup) uses whichever catchment the point falls in.
    comid = comid_from(nldi_get(f"{NLDI}/hydrolocation", {"coords": point, "f": "json"}))
    if comid is None:
        comid = comid_from(nldi_get(f"{NLDI}/comid/position", {"coords": point, "f": "json"}))
    cache[key] = {"comid": comid}
    return cache[key]


def area_for(comid, area_cache):
    """Drainage area for one stream ID.

    First choice: NHDPlus's own total drainage area (TotDASqKm) from USGS's
    'fabric' service. Backup: download the upstream basin polygon from NLDI
    and measure it ourselves in an equal-area projection.
    """
    done = area_cache.get(comid, {})
    if done.get("area_km2") is not None and "nhd_name" in done:
        return done
    record = nldi_get(FABRIC, {"comid": comid, "f": "json"})
    area = fabric_area_km2(record)
    method = "NHDPlus TotDASqKm"
    if area is None:
        area = polygon_area_km2(nldi_get(f"{NLDI}/comid/{comid}/basin", {"f": "json"}))
        method = "basin polygon"
    area_cache[comid] = {"area_km2": area, "method": method if area is not None else None,
                         "nhd_name": nhd_name_from(record)}
    return area_cache[comid]


def run_parallel(func, items, cache, path, label):
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(func, *item, cache) for item in items]
        for i, _ in enumerate(as_completed(jobs), 1):
            if i % 25 == 0 or i == len(jobs):
                save_cache(cache, path)
                print(f"  {label}: {i} of {len(jobs)}", end="\r")
    save_cache(cache, path)
    print()


def main():
    os.makedirs("data", exist_ok=True)
    c = pd.read_csv(CROSSINGS, dtype={"rid": str, "llid": str})
    cache = load_cache()
    todo = [(r.lon, r.lat) for r in c.itertuples()
            if not cache.get(f"{r.lon:.6f},{r.lat:.6f}", {}).get("comid")]
    print(f"Stream IDs already found: {len(c) - len(todo)} | still to find: {len(todo)}")
    run_parallel(look_up, todo, cache, CACHE, "stream IDs")
    c["comid"] = [cache[f"{r.lon:.6f},{r.lat:.6f}"]["comid"] for r in c.itertuples()]

    area_cache = load_cache(AREA_CACHE)
    comids = sorted({x for x in c["comid"] if x})
    todo = [(x,) for x in comids if area_cache.get(x, {}).get("area_km2") is None
            or "nhd_name" not in area_cache.get(x, {})]
    print(f"Different streams: {len(comids)} | areas still to get: {len(todo)}")
    run_parallel(area_for, todo, area_cache, AREA_CACHE, "drainage areas")
    c["area_km2"] = [area_cache.get(x, {}).get("area_km2") if x else None for x in c["comid"]]
    c["area_method"] = [area_cache.get(x, {}).get("method") if x else None for x in c["comid"]]
    c["nhd_name"] = [area_cache.get(x, {}).get("nhd_name", "") if x else "" for x in c["comid"]]
    print("How each area was found:")
    print(c["area_method"].value_counts(dropna=False).to_string())
    c = add_rank_columns(c)
    c.to_csv("outputs/coho_crossings_streamsize.csv", index=False)

    print(f"Crossings with a drainage area: {c['area_km2'].notna().sum()} of {len(c)}")
    print("\nStream size at the crossings (documented coho only):")
    doc = c[c["evidence"] == "Documented now"]
    print(doc["size_class"].value_counts().reindex(SIZE_LABELS).to_string())

    print("\nSize checks (names that don't fit their area):")
    print(c["size_check"].value_counts().to_string())
    odd = c[c["size_check"].str.startswith("check")]
    if len(odd):
        print(odd[["rid", "arm", "stream", "area_mi2", "size_check"]]
              .round({"area_mi2": 1}).to_string(index=False))

    print("\nDo WDFW's and NHDPlus's stream names agree?")
    print(c["name_status"].value_counts().to_string())
    diff = c[c["name_status"] == "different names"]
    if len(diff):
        print(diff[["rid", "arm", "stream", "nhd_name", "area_mi2"]].head(15)
              .round({"area_mi2": 1}).to_string(index=False))

    c["use_rank"] = c["use"].map({"Spawning": 3, "Rearing": 2, "Presence": 1}).fillna(0)
    ranked = rank_small_streams(c)
    ranked.head(25).to_csv("outputs/coho_priority_by_streamsize.csv", index=False)
    cols = ["rid", "arm", "stream", "use", "aadt", "area_mi2", "name_status"]
    print(f"\nSmall documented coho streams with sizes and names that check out: {len(ranked)}")
    print("Top 15 by traffic:")
    print(ranked[cols].head(15).round({"area_mi2": 2}).to_string(index=False))

    old = set(c[c["evidence"] == "Documented now"].nlargest(15, "aadt")["stream"])
    new = set(ranked.head(15)["stream"])
    print(f"\nStreams in both the old (traffic only) and new top 15: {len(old & new)}")
    print("\nSaved: outputs/coho_crossings_streamsize.csv, outputs/coho_priority_by_streamsize.csv")


if __name__ == "__main__":
    main()
