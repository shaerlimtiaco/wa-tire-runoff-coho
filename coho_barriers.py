"""Fix both at once: which coho crossings are also salmon-blocking culverts?

WSDOT is under a court order (the culvert injunction) to replace culverts that
block salmon. When a blocking culvert is replaced, coho can reach the stream
again. If that crossing also carries heavy traffic, the newly opened stream
gets tire-wear runoff. Since the road is already being dug up, the culvert
replacement is the cheapest moment to add stormwater treatment too.

This step matches the 435 coho crossings to the 363 fish passage barriers
from my fish-passage project (King and Pierce counties only):

  Same place = same route, mileposts within 0.10 mile, and within 200 m.
  Then we compare stream IDs (WDFW's LLID, used by both datasets):
    same stream ID        -> confirmed match
    barrier has no ID     -> likely match (location only)
    different stream IDs  -> needs review (could be a side channel or tributary)

Run it in your wa-tire-runoff-coho folder, after coho_streamsize.py.
"""
import numpy as np
import pandas as pd
import requests

CROSSINGS = "outputs/coho_crossings_streamsize.csv"
BARRIERS_URL = ("https://raw.githubusercontent.com/shaerlimtiaco/fish-passage/main/"
                "fish_passage_barriers_located.geojson")
MAX_ARM_DIFF = 0.10    # miles
MAX_DIST_M = 200       # meters


def clean_id(x):
    """Stream IDs can arrive as text, numbers or '123.0'; make them comparable."""
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return ""
    s = str(x).strip()
    return s[:-2] if s.endswith(".0") else s


def meters_between(lon1, lat1, lon2, lat2):
    lon1, lat1, lon2, lat2 = map(np.radians, (lon1, lat1, lon2, lat2))
    a = (np.sin((lat2 - lat1) / 2) ** 2
         + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2)
    return 6_371_000 * 2 * np.arcsin(np.sqrt(a))


def load_barriers():
    feats = requests.get(BARRIERS_URL, timeout=120).json()["features"]
    b = pd.DataFrame([f["properties"] for f in feats])
    b = b.rename(columns={"sr": "rid", "arm": "b_arm", "LLID_Num": "b_llid",
                          "LatWGS84_Meas": "b_lat", "LongWGS84_Meas": "b_lon",
                          "Site_Num": "site_num", "Stream_Name": "b_stream"})
    b["rid"] = b["rid"].astype(str).str.zfill(3)
    b["b_llid"] = b["b_llid"].map(clean_id)
    keep = ["site_num", "rid", "b_arm", "b_lat", "b_lon", "b_llid", "b_stream",
            "on_injunction", "status", "gain_miles", "Percent_Passable_Desc"]
    return b[keep]


def match_barriers(crossings, barriers, max_arm=MAX_ARM_DIFF, max_m=MAX_DIST_M):
    """For each crossing, the closest barrier at the same place (or none)."""
    c = crossings.copy()
    c["llid"] = c["llid"].map(clean_id)
    rows = []
    for x in c.itertuples():
        cand = barriers[barriers["rid"] == x.rid].copy()
        if cand.empty:
            rows.append({})
            continue
        cand["dist_m"] = meters_between(x.lon, x.lat, cand["b_lon"], cand["b_lat"])
        cand["arm_diff"] = (cand["b_arm"] - x.arm).abs()
        # Barriers without a milepost can still match on distance alone (tighter limit).
        ok = (cand["dist_m"] <= max_m) & ((cand["arm_diff"] <= max_arm) |
                                          (cand["b_arm"].isna() & (cand["dist_m"] <= max_m / 2)))
        cand = cand[ok]
        if cand.empty:
            rows.append({})
            continue
        cand["same_id"] = cand["b_llid"] == x.llid
        best = cand.sort_values(["same_id", "dist_m"], ascending=[False, True]).iloc[0]
        if best["same_id"]:
            confidence = "confirmed (same stream ID)"
        elif best["b_llid"] == "":
            confidence = "likely (location only; barrier has no stream ID)"
        else:
            confidence = "review (different stream IDs)"
        rows.append({**best.drop(["same_id"]).to_dict(), "match": confidence})
    m = pd.DataFrame(rows, index=c.index)
    out = pd.concat([c, m.drop(columns=["rid"], errors="ignore")], axis=1)
    if "match" not in out:        # no crossing matched any barrier at all
        out["match"] = None
    out["match"] = out["match"].fillna("no barrier here")
    return out


def priority_group(r):
    if r["evidence"] != "Documented now":
        return "coho not documented"
    if r["size_check"] != "ok" or r["name_status"] == "different names":
        return "needs review"
    return "small stream" if r["area_mi2"] < 10 else "larger stream"


def main():
    c = pd.read_csv(CROSSINGS, dtype={"rid": str, "llid": str})
    c["rid"] = c["rid"].str.zfill(3)
    b = load_barriers()
    out = match_barriers(c, b)
    out["group"] = out.apply(priority_group, axis=1)
    out.to_csv("outputs/coho_crossings_barriers.csv", index=False)

    hit = out[out["match"] != "no barrier here"]
    print(f"Fish passage barriers (King and Pierce): {len(b)} | coho crossings: {len(out)}")
    print(f"Crossings that are also a barrier: {len(hit)} "
          f"(different barriers: {hit['site_num'].nunique()})\n")
    print("How sure is each match?")
    print(hit["match"].value_counts().to_string(), "\n")
    print("Matched crossings by group and injunction:")
    print(pd.crosstab(hit["group"], hit["on_injunction"].map({True: "on injunction", False: "not on injunction"}),
                      margins=True, margins_name="total").to_string(), "\n")

    fix_both = hit[(hit["group"] == "small stream") & (hit["match"] != "review (different stream IDs)")]
    fix_both = fix_both.sort_values("aadt", ascending=False)
    fix_both.to_csv("outputs/fix_both_candidates.csv", index=False)
    cols = ["rid", "arm", "stream", "use", "aadt", "area_mi2", "on_injunction", "status", "match"]
    print(f"Fix both at once: small documented coho streams under traffic that are also barriers: {len(fix_both)}")
    print(fix_both[cols].head(20).round({"area_mi2": 1}).to_string(index=False))

    review = hit[hit["match"] == "review (different stream IDs)"]
    if len(review):
        print(f"\nMatches to check by hand (stream IDs differ): {len(review)}")
        print(review[["rid", "arm", "stream", "b_stream", "dist_m"]].round({"dist_m": 0}).to_string(index=False))
    print("\nSaved: outputs/coho_crossings_barriers.csv, outputs/fix_both_candidates.csv")


if __name__ == "__main__":
    main()
