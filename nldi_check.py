"""Why did every drainage area come back empty? Look at USGS's raw answers.

1. Shows what the saved cache holds for the first 3 crossings.
2. Asks USGS about ONE crossing (Juanita Creek on I-405, a small creek) and
   prints a short piece of each raw answer, so we can see where the stream
   ID and the drainage area actually live.
Nothing is changed or saved.
"""
import json

import pandas as pd
import requests

NLDI = "https://api.water.usgs.gov/nldi/linked-data"

cache = json.load(open("data/nldi_cache.json"))
print(f"1. Cache entries: {len(cache)}")
for k, v in list(cache.items())[:3]:
    print(f"   {k}: {v}")
print(f"   entries with a stream ID: {sum(1 for v in cache.values() if v.get('comid'))}")

c = pd.read_csv("outputs/coho_crossings_traffic.csv", dtype={"rid": str})
pick = c[c["stream"].str.contains("Juanita", na=False)]
row = (pick if len(pick) else c).iloc[0]
point = f"POINT({row['lon']} {row['lat']})"
print(f"\n2. Test crossing: {row['stream']} on route {row['rid']} at {point}")


def show(label, url, params):
    r = requests.get(url, params=params, timeout=60)
    print(f"\n--- {label}: HTTP {r.status_code} ---")
    print(r.text[:1200])
    try:
        return r.json()
    except ValueError:
        return None


hydro = show("hydrolocation", f"{NLDI}/hydrolocation", {"coords": point, "f": "json"})
pos = show("comid/position", f"{NLDI}/comid/position", {"coords": point, "f": "json"})

comid = None
for ans in (hydro, pos):
    for f in (ans or {}).get("features", []):
        p = f.get("properties", {})
        for key in ("comid", "identifier", "nhdplus_comid"):
            if p.get(key):
                comid = comid or str(p[key])
print(f"\nStream ID found: {comid}")

if comid:
    tot = show("tot characteristics", f"{NLDI}/comid/{comid}/tot", {"f": "json"})
    names = [ch.get("characteristic_id") for ch in (tot or {}).get("characteristics", [])]
    print(f"\nCharacteristic names returned ({len(names)}):")
    print(", ".join(str(n) for n in names[:60]))
    area_like = [n for n in names if n and ("AREA" in n.upper() or "DA" in n.upper())]
    print(f"Names that look like area: {area_like}")
