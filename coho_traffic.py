"""Tire chemicals and salmon, Lesson 3: how much traffic passes over each coho crossing?

Tire-wear runoff grows with traffic, so the crossings that matter most are
busy highways over streams where coho are KNOWN to live. This step:

  1. Gives each crossing the traffic of the highway segment it sits on, by
     milepost (the same event match as before). Traffic, truck share and
     speed come from the emissions project's segment file.
  2. Sorts the evidence that coho are there into three tiers:
       Documented now      - Documented, Artificial - Documented, Transported - Documented
       Modeled or presumed - Modeled, Presumed, Potential
       Historic only       - Historic - Documented (coho were recorded in the past)
     The ranking uses only "Documented now", so we never put a crossing at the
     top of the list on a guess.
  3. Ranks documented crossings by daily vehicles, then by how coho use the
     stream (spawning, then rearing, then presence).

Run it in your wa-tire-runoff-coho folder after coho_crossings.py.
"""
import pandas as pd

CROSSINGS = "outputs/coho_crossings.csv"
SEGMENTS = "../wa-highway-emissions/outputs/segment_co2_by_vehicle.csv"

TIERS = {
    "Documented": "Documented now",
    "Artificial - Documented": "Documented now",
    "Transported - Documented": "Documented now",
    "Modeled": "Modeled or presumed",
    "Presumed": "Modeled or presumed",
    "Potential": "Modeled or presumed",
    "Historic - Documented": "Historic only",
}
USE_RANK = {"Spawning": 3, "Rearing": 2, "Presence": 1}
BANDS = [0, 10_000, 25_000, 50_000, 100_000, 10**7]
BAND_LABELS = ["under 10k", "10k-25k", "25k-50k", "50k-100k", "100k+"]


def add_traffic(crossings, seg):
    """Traffic for each crossing from the segment whose mileposts contain it."""
    rows = []
    for c in crossings.itertuples():
        s = seg[(seg["rid"] == c.rid) & (seg["begin"] <= c.arm) & (seg["end"] >= c.arm)]
        if s.empty:
            rows.append({"aadt": None, "truck_aadt": None, "speed_mph": None})
            continue
        s = s.iloc[0]
        rows.append({"aadt": s["aadt"],
                     "truck_aadt": round(s["aadt"] * (s["single_unit_share"] + s["combination_share"])),
                     "speed_mph": s["speed_mph"]})
    return pd.concat([crossings.reset_index(drop=True), pd.DataFrame(rows)], axis=1)


def add_tiers(crossings):
    c = crossings.copy()
    c["evidence"] = c["distribution"].map(TIERS).fillna("Other")
    c["use_rank"] = c["use"].map(USE_RANK).fillna(0)
    c["traffic_band"] = pd.cut(c["aadt"], BANDS, labels=BAND_LABELS, right=False)
    return c


def rank_priority(c):
    """Documented crossings only, busiest first; spawning breaks ties."""
    doc = c[(c["evidence"] == "Documented now") & c["aadt"].notna()]
    return doc.sort_values(["aadt", "use_rank"], ascending=False).reset_index(drop=True)


def main():
    crossings = pd.read_csv(CROSSINGS, dtype={"rid": str, "llid": str})
    seg = pd.read_csv(SEGMENTS, dtype={"rid": str})
    c = add_tiers(add_traffic(crossings, seg))
    c.to_csv("outputs/coho_crossings_traffic.csv", index=False)

    missing = c["aadt"].isna().sum()
    print(f"Crossings: {len(c)} | with traffic: {len(c) - missing} | "
          f"no traffic data (in a gap between traffic sections): {missing}\n")

    print("Crossings by traffic and evidence:")
    print(pd.crosstab(c["traffic_band"], c["evidence"], margins=True, margins_name="total").to_string(), "\n")

    top = rank_priority(c)
    top.head(25).to_csv("outputs/coho_priority_top25.csv", index=False)
    cols = ["rid", "arm", "stream", "use", "aadt", "truck_aadt", "speed_mph"]
    print("Top 15 crossings: busiest highways over streams where coho are documented:")
    print(top[cols].head(15).to_string(index=False), "\n")

    busy = top[top["aadt"] >= 100_000]
    print(f"Documented coho crossings with 100,000+ vehicles a day: {len(busy)} "
          f"({(busy['use'] == 'Spawning').sum()} of them spawning streams)")
    print(f"Vehicles a day passing over documented coho streams, summed over all crossings: "
          f"{top['aadt'].sum():,.0f}\n")

    by_route = (top.groupby("rid")
                   .agg(crossings=("arm", "size"), median_aadt=("aadt", "median"),
                        spawning=("use", lambda u: (u == "Spawning").sum()))
                   .sort_values("crossings", ascending=False))
    print("Documented crossings by route (top 10):")
    print(by_route.head(10).to_string())
    print("\nSaved: outputs/coho_crossings_traffic.csv, outputs/coho_priority_top25.csv")


if __name__ == "__main__":
    main()
