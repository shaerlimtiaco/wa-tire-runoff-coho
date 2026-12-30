# Tire Chemicals and Coho Salmon at Washington Highway Crossings

[![tests](https://github.com/shaerlimtiaco/wa-tire-runoff-coho/actions/workflows/tests.yml/badge.svg)](https://github.com/shaerlimtiaco/wa-tire-runoff-coho/actions/workflows/tests.yml)

**Where do busy state highways cross small streams that coho salmon use?**

When it rains, dust from tire wear washes off roads into streams. A chemical in that dust, **6PPD-quinone**, kills coho salmon at very low concentrations. It was identified in 2020 by researchers at the University of Washington and Washington State University. The damage is worst where heavy traffic drains into **small** urban streams, because there's little water to dilute the runoff. The Washington Department of Ecology lists protecting small streams and coho habitat as a priority.

This project finds every place where 31 Washington state highways cross a coho stream. It gives each crossing its traffic and the size of the stream at that point. Then it ranks the small coho streams under the heaviest traffic, the places where stormwater treatment would likely help most.

It builds on two earlier projects: [wa-highway-lrs](https://github.com/shaerlimtiaco/wa-highway-lrs) (highway segments by milepost) and [wa-highway-emissions](https://github.com/shaerlimtiaco/wa-highway-emissions) (traffic and truck counts per segment).

## Key findings

- **435 highway–coho stream crossings** on 1,586 miles of state highway. 329 of them are on streams where WDFW has **documented** coho.
- **49 documented crossings carry 100,000+ vehicles a day**, and 11 of those are spawning streams.
- **Stream size changes the picture.** Ranking by traffic alone puts big rivers like the Puyallup, Duwamish and Snohomish at the top, but big rivers dilute runoff heavily. Ranking small streams (under 10 sq mi of drainage area) by traffic leaves only 6 of the original top 15 in place.
- **The top small-stream crossings** are urban creeks under I-5, I-405, I-90 and SR 167: Wapato Creek (216,000 vehicles a day, 5.9 sq mi), West Hylebos Creek, North Creek, Juanita Creek (a spawning stream), Black River, McAleer Creek, Sunset Creek, Coal Creek, and a cluster of small streams under SR 167 in the Kent valley.
- **The watersheds above 57 of 220 small and medium documented crossings are over 25% paved**, the level at which streams rarely stay healthy. The busiest of them, such as Wapato, Hylebos, North and Black River creeks, are 37–51% paved. Those streams take tire runoff from everywhere upstream, not just from the highway.

## Fix both at once: crossings that are also salmon-blocking culverts

WSDOT is under a court order (the culvert injunction) to replace culverts that block salmon. When a culvert is replaced, coho can reach the stream again. If the crossing also carries heavy traffic, the reopened stream gets tire-wear runoff, and the construction project is the cheapest moment to add stormwater treatment too.

`coho_barriers.py` matches the crossings to the 363 barriers from my [fish-passage](https://github.com/shaerlimtiaco/fish-passage) project (King and Pierce counties only). A match needs the same route, mileposts within 0.10 mile and locations within 200 m. Then the WDFW stream IDs are compared to grade confidence.

- **52 crossings are also barriers** (52 different barriers). 32 are confirmed by the same stream ID, 16 are likely (the barrier has no stream ID), and 4 need review (different stream IDs).
- **42 of the 52 are on the injunction list.**
- **23 are small documented coho streams under traffic.** Most are "in design," the window when runoff treatment could still be added. Examples:
  - SR 167 over Spring Brook Creek (105,000 vehicles a day)
  - SR 512 (84,000)
  - Soderman Creek under I-90, a spawning stream
  - A cluster of spawning streams under SR 18
- **Three are already under construction contract:** Juanita Creek (I-405), Sunset Creek and Lewis Creek (I-90). Those are worth checking to see whether the projects include runoff treatment.
- **Some of the busiest small streams, like Wapato and West Hylebos creeks under I-5, aren't barrier sites.** Runoff treatment there would have to be its own project.

## Method

1. **Look at the data first** (`coho_explore.py`). WDFW's Statewide Washington Integrated Fish Distribution (SWIFD) has a coho layer of 11,887 stream lines. Each line records how coho use the stream (spawning, rearing, presence) and how that's known (documented, modeled, presumed, historic, and others).
2. **Find the crossings** (`coho_crossings.py`):
   - Build each highway as a line from WSDOT's route points, one every 0.01 mile. Where the mileposts jump, the line is broken so no fake road is drawn across a gap.
   - Intersect the highway lines with the coho stream lines, in Washington State Plane South (EPSG:2927, feet).
   - Give each crossing the milepost (ARM) of the nearest point on the same route.
   - Merge duplicates where one stream crosses the same road twice within 0.05 mile, keeping the strongest use.

   Result: 486 raw hits became 435 crossings. The median distance to a route point is 14 ft (max 41 ft).
3. **Add traffic** (`coho_traffic.py`):
   - Match each crossing to its highway segment by milepost to get traffic, truck counts and speed.
   - Group the evidence into three tiers: documented now, modeled or presumed, and historic only.
   - Only documented crossings are ranked, so nothing reaches the top on a guess.
4. **Add stream size** (`coho_streamsize.py`):
   - Find the national stream ID (an NHDPlus COMID) for each crossing with USGS's Network-Linked Data Index (NLDI).
   - Get the total upstream drainage area from NHDPlus (`TotDASqKm`). For 31 streams with no NHDPlus record, download the upstream basin outline from NLDI and measure it in an equal-area projection.
   - Check every match before trusting it (see below).

## How the matches were checked

WDFW maps streams at 1:24,000, and NHDPlus version 2 at 1:100,000, so some small creeks in WDFW's data don't exist in NHDPlus. A crossing on one of those creeks gets matched to the nearest stream that *is* mapped, which can be a big river. So:

- **Size check.** It flags a "Creek" draining 200+ sq mi, or a "River" draining under 5. Six creeks were flagged; for example, Swam Creek was matched to the Puyallup River at 986 sq mi.
- **Slough check.** Delta channels like Union, Steamboat and Ebey sloughs carry diluted river water, so their small drainage area is misleading. Seven were flagged.
- **Name check.** It compares WDFW's stream name with NHDPlus's.
  - 232 matched.
  - 11 were different, for example Berwick Creek → Newaukum River.
  - 122 crossings had no NHDPlus name, and 70 had no WDFW name, so those can't be checked by name.

Flagged crossings and mismatched names are kept out of the ranking.

## What I caught along the way

- **A ranking that answered the wrong question.** Traffic alone put big rivers at the top. Adding stream size fixed it.
- **A ratio that exploded.** At first I ranked by vehicles ÷ drainage area. Dividing by a tiny area magnifies any error in it: 0.4 vs. 0.8 sq mi doubles the score. Ranking by traffic *within* the small-stream group is steadier.
- **A false alarm I checked before "fixing."** Juanita Creek's 0.52 sq mi looked too small, since it's Kirkland's largest basin. But I-405 crosses it about 700 m from its mapped source, so very little land drains to that point. The value was right.
- **A service that changed.** My first drainage-area lookup returned "404 Not Found" for every stream: the NLDI characteristics endpoint described in a USGS blog post isn't in the current API. The script reported "0 of 435" instead of crashing. A diagnostic script (`nldi_check.py`) showed the raw answers, and I switched to NHDPlus's own drainage area field.
- **An invisible space.** NHDPlus stores some missing names as a single space, so the name check read them as "different names." Stripping spaces moved 17 crossings from "different" to "unnamed."
- **A crash with no crossings.** The tests found that a route with no coho streams would crash instead of returning an empty list.

## How paved is the watershed upstream?

Traffic at the crossing is only part of the runoff. Every roof, parking lot and street upstream also drains to the stream. `coho_basins.py` measures how much of each crossing's watershed is paved.

1. **Crossings:** the documented coho crossings on small and medium streams (under 100 sq mi) that passed the size and name checks: **223 crossings on 176 streams**. Three more were set aside by the outline check (below), leaving **220**.
2. **Watersheds:** the full upstream watershed of each stream from the USGS Network-Linked Data Index (NLDI).
3. **Paved share:** the average of the **2025 Annual NLCD Fractional Impervious Surface** (USGS/MRLC, 30 m pixels) inside each watershed. Pixel values run 0–100%; values above 100 mean no data and are skipped.
4. **Bands:** each watershed goes into a band of the **Impervious Cover Model** (Center for Watershed Protection): under 10% is *sensitive*, 10–25% *impacted*, and 25% or more *non-supporting*.

| Band | Crossings |
|---|---|
| Sensitive (under 10% paved) | 122 |
| Impacted (10–25%) | 41 |
| **Non-supporting (25%+)** | **57** |

The busiest crossings in the non-supporting band are urban creeks under I-5, I-405, I-90 and SR 167:

| Highway | Milepost | Stream | Vehicles a day | Watershed (sq mi) | Paved |
|---|---|---|---|---|---|
| I-5 | 136.6 | Wapato Creek | 216,000 | 5.9 | 36.6% |
| I-5 | 138.8 | Hylebos Creek | 206,000 | 18.2 | 40.8% |
| I-5 | 139.1 | West Hylebos Creek | 206,000 | 9.2 | 42.9% |
| I-5 | 187.0 | North Creek | 179,000 | 5.8 | 47.1% |
| I-405 | 12.7 | Richards Creek | 176,000 | 12.7 | 42.7% |
| I-405 | 1.6 | Black River | 169,000 | 7.0 | 51.4% |
| I-5 | 177.9 | McAleer Creek | 156,000 | 7.7 | 45.8% |
| I-5 | 182.7 | Swamp Creek | 147,000 | 13.2 | 46.0% |
| I-90 | 8.6 | Sunset Creek | 145,000 | 3.6 | 45.4% |

The full ranking is in `outputs/coho_priority_impervious.csv`.

**The busiest crossings drain the most-paved land.** Ranked by traffic alone, **18 of the 20 busiest crossings** drain watersheds over 25% paved, including the **9 busiest**. The two exceptions, May Creek (19%) and Quilceda Creek (21%), have watersheds that reach into forest or farmland.

**Outline check.** Moxlie Creek in Olympia first came back only 8% paved, which looked wrong for a creek piped under downtown. Its crossing had been matched to the NHDPlus segment for **Budd Inlet**, the saltwater bay, and NLDI returned everything upstream of the bay: about 15,800 km² for a creek that drains 33 km². Two fixes followed:

1. Crossings whose WDFW and NHDPlus names disagree are now left out, as they already were on the map (3 crossings).
2. Each watershed outline's area is compared with the drainage area NHDPlus lists for its segment. An outline more than twice as big, or under half as big, is set aside. This caught 3 more shoreline streams under SR 104 and SR 509 whose outlines came back at 18,000–29,000 km².

Juanita Creek's small watershed (0.5 sq mi) looked suspicious too, but it passed: the outline and NHDPlus agree, and the I-405 crossing is near the creek's headwaters.

**Heavily paved patches.** For the top 15 watersheds, the pixels that are 50% or more paved are turned into polygons with [eo-toolkit](https://github.com/leotrek/eo-toolkit)'s `extract_features` (`outputs/high_impervious_patches.geojson`): 5,154 patches covering 176 km². These show *where* in each watershed runoff treatment could go.

**Area check.** NLCD's Albers projection is equal-area, so every pixel covers exactly 900 m², and pixel count × 900 is an independent measure of patch area. eo-toolkit measures area on the ellipsoid instead. The two agreed within 0.05% in all 15 watersheds.

**Two downloads.** MRLC limits each download to 100,000 km², so the region came in two pieces: Puget Sound, then Skagit and Whatcom counties. My first run left out 13 crossings from Mount Vernon to Blaine with no data at all; that's how I found the gap. The script now takes several rasters and measures each watershed in whichever one covers it best.

## 41 years of paving (1985–2025)

`cloud_native.py` turns all 82 NLCD rasters (41 years × 2 downloads) into Cloud-Optimized GeoTIFFs (6.9 GB → 0.6 GB, lossless) and a STAC catalog validated against the official schemas. `impervious_trend.py` then reads that catalog, stacks each download's years into one lazy xarray/dask cube, saves it as Zarr (chunks that hold all 41 years for one patch of ground) and measures the mean impervious cover of every watershed in every year.

| | |
| --- | --- |
| Watersheds measured | 173 |
| Median change, 1985 → 2025 | **+3.2 percentage points** |
| Moved into a worse Impervious Cover Model band | **39** |
| sensitive → impacted | 23 |
| impacted → non-supporting | 14 |
| sensitive → non-supporting | 2 |

Examples (`outputs/impervious_change.csv` has every watershed):

| Stream | 1985 | 2025 | Change |
| --- | --- | --- | --- |
| Spring Brook Creek | 43.8% | 68.6% | +24.8 |
| Lewis Creek (crossed 25% in 1998) | 8.8% | 29.1% | +20.3 |
| Hylebos Creek | 25.2% | 40.8% | +15.6 |
| Anderson Creek (crossed 10% in 2010) | 1.6% | 17.3% | +15.7 |

Some names (North Creek, Clover Creek, unnamed streams) belong to more than one stream, so the outputs identify each watershed by its NHDPlus COMID.

**Cross-check.** The 2025 values match the one-year measurement earlier in this README (North Creek 47.1%, Richards Creek 42.7%), so the cube reproduces the original method.

**A bug this step caught.** The first run couldn't open any COG: the STAC links pointed inside each item's folder instead of at `cloud/cogs`. Schema validation passed because it checks a link's format, not whether the file exists. Built from relative paths, the links were joined twice; `cloud_native.py` now resolves paths first, and a test builds the catalog the way the command line does and opens every link.

**Limits.** Annual NLCD's earliest years are modeled back from later imagery, so 1985–1990 values are less certain than recent ones. A watershed's mean can rise when development spreads anywhere upstream, not only near the crossing.

## Checking the watersheds from raw elevation data

The watershed outlines above come from USGS NLDI. To check them independently, `terrain.py` draws each watershed again from bare-earth elevation alone and compares the two.

**How it works:**
1. Reads the USGS 3DEP 1/3 arc-second elevation tiles straight from their Cloud-Optimized GeoTIFFs on public AWS S3, without downloading whole files, and reprojects them to UTM zone 10N at 10 m.
2. Fills pits so water can always flow downhill to an edge (priority-flood with a small slope across flats; Barnes et al. 2014).
3. Points each cell at its steepest downhill neighbor (D8) and counts how many cells drain through each cell.
4. Moves the crossing onto the nearby stream cell with the most flow, collects every cell that drains to it, and turns that area into a polygon.
5. Compares it with the NLDI outline: area ratio, and overlap (shared area ÷ combined area; 1.0 is a perfect match).

**The first run found digital dams.** Three of the five busiest crossings came back with watersheds under 0.1 km². A bare-earth elevation model shows the highway embankment but not the culvert underneath, so the road looks like a dam and the stream "ends" at the freeway. The fix is **hydro-enforcement**: carving the NHDPlus stream lines (from NLDI) 20 m into the elevation model so water can pass through the embankment.

| Crossing | No stream burning | With stream burning | NLDI |
|---|---|---|---|
| Hylebos Creek | 0.09 km², overlap 0.00 | **47.57 km², overlap 0.82** | 46.99 km² |
| West Hylebos Creek | 34.81 km², overlap 0.65 | 26.75 km², overlap 0.82 | 23.84 km² |
| Richards Creek | 40.50 km², overlap 0.76 | 40.53 km², overlap 0.76 | 32.80 km² |
| Wapato Creek | 0.02 km², overlap 0.00 | 11.40 km², overlap 0.45 | 15.04 km² |
| North Creek | 4.72 km², overlap 0.27 | 4.72 km², overlap 0.27 | 15.01 km² |
| **Median** | overlap 0.27, area ratio 0.31 | **overlap 0.76, area ratio 1.01** | |

**Snapping: a fix that made things worse.** Diagnostics showed most crossings sit within 10 m of the mapped stream, yet snapping moved them over 100 m. I tried snapping to the *nearest* burned stream cell instead of the one with the most flow. Wapato and Richards then collapsed to 0 km² and the median overlap fell back to 0.27. The reason: NHDPlus lines are mapped at 1:100,000, so in places the line runs tens of meters beside the real valley floor. Even carved 20 m down, that trench is higher than the real channel next to it, water leaves it, and the nearest trench cell drains almost nothing. Snapping to the most flow follows where water actually runs in the elevation model, so it stays the default. `--snap nearest` keeps the other rule for comparison.

**What's still off:**
- **Wapato Creek** runs through flat farmland and ditches in the Fife valley. On nearly flat ground, small elevation errors decide where water goes, and ditches and pumps move water in ways the terrain doesn't show.
- **North Creek** gives the same 4.7 km² whether streams are burned or not, and with either snapping rule. Since nothing in the method moves it, the difference likely lies outside it: the crossing may sit on a branch rather than the main stem, or NLDI's basin may include area connected by storm pipes. I haven't confirmed which.

Outputs: `outputs/terrain_vs_nldi.csv` and `outputs/terrain_watersheds.geojson`; `--no-burn` and `--snap nearest` runs write separate files.

### Pit filling in Rust

Pit filling (step 2) is the slowest step, because it visits every cell one at a time through a priority queue. `rust/pitfill` is a line-by-line Rust port of `priority_flood_fill`. It visits cells in exactly the same order (same neighbor order, same tie-breaking), so the two give identical answers, and `rust_fill.py` checks that before timing them.

| Elevation grid | Python | Rust | Speedup | Biggest difference |
|---|---|---|---|---|
| Real 3DEP around Wapato Creek (804,000 cells) | 5.05 s | 0.108 s | 47× | 0 m |
| Made-up terrain with pits (2,250,000 cells) | 15.95 s | 0.345 s | 46× | 0 m |

Timed on a Windows 10 desktop; the Rust time covers the fill only, not reading and writing the grid. The Rust code uses only the standard library, and GitHub Actions runs its tests and the Python-vs-Rust match test on every push.

```
cd rust/pitfill
cargo test --release
cargo build --release
cd ../..
python rust_fill.py --real
```

## Limits (read before quoting the results)

- **A crossing is a stand-in for runoff.** Roads also drain to streams through storm pipes and outfalls away from the crossings. This project doesn't use WSDOT's stormwater outfall data.
- **Urban drainage is bigger than the natural watershed.** Storm pipes carry runoff across watershed lines, so the real area draining to a city creek can be larger than NHDPlus shows.
- **Many matches can't be checked by name.** Over half the small-stream top 15 are unnamed in one dataset or the other.
- **Distribution categories are WDFW's labels.** I treated Documented, Artificial – Documented and Transported – Documented as current evidence, but I haven't confirmed WDFW's exact definitions.
- **Traffic is a proxy for tire wear.** Braking, speed, grade and truck share also matter; truck counts are included in the outputs for that reason.
- **The Impervious Cover Model is a general rule of thumb.** It comes from many studies of stream health, but local soils, forest cover and stormwater ponds change how a given stream responds. NLCD impervious values are satellite-based estimates.
- **No measurements of 6PPD-quinone were used.** This is a screening map of where to look, not a finding of where fish are dying.

## Tests

`pytest -v` runs 92 tests, plus 4 Rust tests (`cargo test`) on small made-up data with known answers. They run automatically on GitHub Actions for every push. They cover:

- Breaking road lines at milepost gaps
- Finding crossings, and finding none where a stream passes through a gap
- Merging split streams and keeping the strongest use
- Taking mileposts only from the crossing's own route
- Matching traffic to segments
- Evidence tiers
- Size, slough and name checks, including the blank-space case
- Reading USGS answers
- Basin area in an equal-area projection
- The final ranking
- Matching crossings to barriers (confirmed, likely, review, too far, wrong route, no milepost)
- Watershed impervious cover: band edges, skipping no-data pixels, eo-toolkit patch areas against a pixel count, choosing between two rasters, leaving out name mismatches, and the outline check
- Cloud-Optimized GeoTIFFs and STAC: lossless conversion, overviews that never invent values, catalog dates and footprints, skipping sidecar files
- Terrain: filling pits and flats, flow directions and accumulation on a made-up valley, a made-up highway embankment that cuts off the watershed until the stream is burned through it, and both snapping rules
- Rust pit filler: gives exactly the same answer as the Python version
- 41-year cube: STAC to lazy cube, Zarr round trip, hand-computed yearly means, no-data handling, agreement with the one-year method, choosing between downloads, threshold years, and STAC links built from relative paths

I broke each of 21 rules on purpose to confirm a test fails. Two broken rules slipped through at first, own-route mileposts and the 200 m limit, so I strengthened those tests until they caught them. The tests also found two crashes: a route with no coho streams, and a run where no crossing matched a barrier.

## Files

| File | What it does |
|---|---|
| `coho_explore.py` | Lists WDFW's fish layers and the coho layer's fields |
| `coho_crossings.py` | Finds highway–coho stream crossings and their mileposts |
| `coho_traffic.py` | Adds traffic and evidence tiers; ranks by traffic |
| `coho_streamsize.py` | Adds drainage area and checks; ranks small streams |
| `coho_barriers.py` | Matches crossings to fish passage barriers; lists "fix both" candidates |
| `coho_basins.py` | Measures impervious cover in each crossing's watershed; ranks by band, then traffic |
| `cloud_native.py` | Converts NLCD rasters to Cloud-Optimized GeoTIFFs and builds a STAC catalog |
| `impervious_trend.py` | Stacks 41 years of COGs into Zarr cubes and measures paving change per watershed |
| `rust/pitfill/` | Rust port of the pit-filling step |
| `rust_fill.py` | Checks that the Rust and Python pit fillers agree and times both |
| `terrain.py` | Draws watersheds from 3DEP elevation on AWS and compares them with NLDI |
| `map.html` | Interactive map of the crossings and their watersheds, shaded by paved share |
| `nldi_check.py` | Diagnostic: prints raw USGS NLDI answers for one crossing |
| `tests/` | Automated tests |
| `outputs/` | Results as CSV files |

## Run it

```
pip install -r requirements.txt
python coho_crossings.py
python coho_traffic.py
python coho_streamsize.py
python coho_barriers.py
python coho_basins.py --impervious south.tiff north.tiff
python cloud_native.py cog data/nlcd data/nlcd_north --out cloud/cogs
python cloud_native.py stac cloud/cogs --out cloud/stac
python impervious_trend.py
python terrain.py --top 5
pytest -v
```

The scripts expect `wa-highway-lrs` and `wa-highway-emissions` in folders next to this one. Downloads are cached in `data/`, which isn't committed. The first run takes a while; later runs are fast.

`coho_basins.py` needs the NLCD rasters, which are too big to commit. Download **Annual NLCD Fractional Impervious Surface** for your area from the [MRLC viewer](https://www.mrlc.gov/viewer/) and pass the 2025 GeoTIFF(s) to `--impervious`.

## Data sources

- WDFW and NWIFC: Statewide Washington Integrated Fish Distribution (SWIFD), coho layer
- WSDOT: AllStateRoutePoints; traffic and truck counts through wa-highway-emissions
- USGS: Network-Linked Data Index (NLDI) and NHDPlus version 2 flowline attributes; NLDI basin outlines
- USGS / MRLC: Annual NLCD Collection 1 Fractional Impervious Surface, 1985–2025
- Center for Watershed Protection: Impervious Cover Model
- USGS 3DEP 1/3 arc-second elevation, Cloud-Optimized GeoTIFFs on AWS (prd-tnm)
- Barnes, Lehman and Mulla (2014), priority-flood depression filling
- LeoTrek eo-toolkit: raster-to-polygon feature extraction
- Background: Washington Department of Ecology, WDFW and USGS 6PPD-quinone pages; University of Washington (2020)
