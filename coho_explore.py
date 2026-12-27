"""Tire chemicals and salmon, Lesson 1: look at the fish data before using it.

Question for the whole project: which state highway stretches carry heavy
traffic where they cross streams that coho salmon use? Tire-wear runoff
(6PPD-quinone) from busy roads kills coho, so those crossings are where
stormwater treatment would help most.

This step only READS WDFW's fish distribution service (SWIFD) and prints:
  1. the layers in the service, with coho layers marked
  2. each coho layer's fields, record count and one sample record
  3. the fields of the all-species layer, in case we need it instead

Nothing is saved. Run it in your new wa-tire-runoff-coho folder.
"""
import requests

BY_SPECIES = "https://geodataservices.wdfw.wa.gov/arcgis/rest/services/FP_Projects/SWIFD/MapServer"
ALL_SPECIES = "https://geodataservices.wdfw.wa.gov/arcgis/rest/services/MapServices/SWIFD/MapServer/0"


def get(url, **params):
    params.setdefault("f", "json")
    r = requests.get(url, params=params, timeout=120)
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise SystemExit(f"Service error at {url}: {data['error']}")
    return data


def show_fields(info):
    for f in info.get("fields", []):
        print(f"     {f['name']:<32} {f.get('alias', ''):<36} {f['type'].replace('esriFieldType', '')}")


service = get(BY_SPECIES)
print("1. Layers in the by-species service (* = coho):")
coho_ids = []
for lyr in service.get("layers", []):
    is_coho = "coho" in lyr["name"].lower()
    if is_coho:
        coho_ids.append(lyr["id"])
    print(f"   {'*' if is_coho else ' '} {lyr['id']:>3}  {lyr['name']}")

for lid in coho_ids:
    url = f"{BY_SPECIES}/{lid}"
    info = get(url)
    count = get(url + "/query", where="1=1", returnCountOnly="true").get("count")
    print(f"\n2. Layer {lid}: {info['name']} | geometry: {info.get('geometryType')} | "
          f"records: {count} | coordinate system: {info.get('extent', {}).get('spatialReference', {}).get('wkid')}")
    print("   Fields:")
    show_fields(info)
    sample = get(url + "/query", where="1=1", outFields="*", returnGeometry="false",
                 resultRecordCount=1).get("features", [])
    if sample:
        print("   One sample record:")
        for k, v in sample[0]["attributes"].items():
            print(f"     {k:<32} {v}")

if not coho_ids:
    print("\n(No layer name contains 'coho'; we'll filter the all-species layer instead.)")

print("\n3. Fields in the all-species layer:")
show_fields(get(ALL_SPECIES))
