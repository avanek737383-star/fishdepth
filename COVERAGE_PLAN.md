# FishDepth Coverage Plan — "everywhere, like i-Boating has"

Agreed direction (Andrew, Dec 9 2026): build charts from the same PRIMARY data
i-Boating uses (NOAA ENC, state DNR surveys), never from i-Boating's own
rendering or tiles — their compilation is licensed; the underlying public
data is not. Andrew's i-Boating popup for the Straits of Mackinac literally
exposes S-57 classes (DEPARE, RECTR), confirming NOAA ENC underneath.

## Phase 1 — DONE (Dec 9 2026, commits e8fd1c1 + 5829e9d)
1. **Upper Crooked Lake (priority 1).** The state GIS "Inland Lake Contours"
   layer has NO vector contours for this lake (2 shoreline-only features in
   its full extent) — it was never digitized. Its only published survey is
   the DNR/Institute for Fisheries Research paper Lake Inventory Map
   "Crooked Lake (Upper Part)" (marginal survey & soundings 1949, inventory
   1963; 5-ft contour interval). That sheet is now downloaded, georeferenced
   to the modern shoreline (trimmed-ICP affine fit; main-basin median
   residual 23 m) and served in-app as an alpha-ink overlay
   (/api/survey-sheets, layers-modal toggle). Companion sheet
   CROOKED_LAKE.pdf is the LOWER basin (417 ac, 1950) — same treatment is a
   drop-in whenever wanted.
   - Depth sanity: sheet contours/soundings agree with the ~30 ft class
     depths Andrew sees in i-Boating (deepest soundings ≈29.5 ft). Note a
     secondary source (Four Township carrying-capacity study) claims a
     48 ft max "from state depth contours" — the DNR sheet itself does not
     show water that deep; trust the sheet.
   - Remaining rendering work (optional): heads-up vectorization of the
     sheet's contours over this overlay as backdrop → true vector lines
     with DEPTH_FT, eligible for labels/bearing targeting like other lakes.
     The scan's halftone bottom-type fills (marl/peat) defeat naive
     auto-tracing in the deep basins; this is careful manual/semi-auto work,
     not a script run.
2. **Loading fix (all layers).** Root cause was latency + abort starvation,
   not a dead source: ~12 s uncached viewport fan-out to the state ArcGIS
   (5 services + boundary masking) and a 2.1 MB full-precision payload,
   while the frontend aborted/restarted on every map move. Fixed with
   geometryPrecision=6, 6-dp output rounding, a 0.01° snapped 1 h viewport
   cache, in-flight coalescing, and a 600 ms frontend debounce. Fresh Lake
   Michigan view: 12.0 s → 6.8 s, 323 contours, payload −35%.

## Phase 2 — Great Lakes full ENC rendering — INTERIM SCOPE DONE (Dec 9 2026)
Local ingest of all 499 Michigan-package cells (20,538 DEPCNT contours, 15,583
DEPARE depth areas, 124,182 SOUNDG soundings; metres converted to feet at ingest)
into data/enc/enc.db (SQLite + RTree, per-class, band-aware chart selection).
/api/contours now serves ENC contours/soundings/depth areas wherever chart cells
cover the view, replacing the live state-GIS Great Lakes fan-out; the UI renders
graded-blue DEPARE shading and feet sounding numerals (zoom >= 12) with layer
toggles. Local ENC query ~0.1 s vs ~6.8 s for the old path. The downloaded cells
+ built store live in data/enc/ (gitignored data; rebuild any time with
ingest_enc.py).

Remaining classes landed the same day (Dec 9 2026, follow-up commit): SBDARE
seabed areas (3,227 labeled from NATSUR), aids to navigation (5,090 stored
points: BOYLAT/BOYSPP buoys + BCNLAT/BCNSPP beacons, with LIGHTS merged onto a
co-located aid within 50 m at ingest -- 2,458 of 3,336 lights merged -- and
unmatched lights kept as their own points; characteristics composed from
LITCHR/COLOUR/SIGGRP/SIGPER, e.g. "Fl(2) G 6s"), BRIDGE (1,306 spans;
VERCLR/HORCLR converted to feet; served merged across bands because the
clearance attributes live on the coarser bands' copies -- the Mackinac Bridge's
band-5 feature carries none, its band-2/4 main-span copy carries 134.8 ft
vertical / 3,000 ft horizontal), WRECKS (751; CATWRK words + VALSOU least depth
where charted) and route lines (1,395). All render through /api/contours with
their own layers-modal toggles, zoom-aware and density-capped like the
soundings. Package gap, stated plainly: the Michigan package contains ZERO
FERWRT and ZERO RCRTCL features (the layers are absent entirely) -- its ferry
and recommended-track lines are charted as RECTRC (1,205) and NAVLNE (190),
which are ingested; the ingest still handles FERWRT/RCRTCL for other districts'
packages.
Source: NOAA ENC (S-57), free from charts.noaa.gov — full catalog zip
770 MB, Michigan state zip 30 MB, ENC Product Catalog XML for scripted
weekly updates; also NOAA "ENC Direct to GIS" Esri REST services. Public
domain (US federal work). Great Lakes coverage is complete (harbor,
approach, coastal, general, and overview cells, incl. Lake Michigan
14901-series and the Straits).
Pipeline: download cells → parse S-57 (GDAL/OGR S-57 driver) → store
per-class GeoJSON in local SQLite/GeoPackage with bbox indexing → serve
through the existing /api/contours-style viewport API (replacing the live
state-GIS fan-out for the lakes; the state elevation layers 0–3 it uses
today are themselves derived from these surveys). Local data also kills
the remaining ~7 s latency for lake views.
ENC class → visual element mapping (the i-Boating look):
- DEPARE (depth areas, DRVAL1/DRVAL2) → graded-blue depth shading
- DEPCNT (VALDCO) → black contour lines (existing renderer)
- SOUNDG → sounding numerals in FEET (ENC stores meters; convert)
- SBDARE (NATSUR) → seabed labels (clay/gravel/stone/sand…)
- BOYLAT/BOYSPP + LIGHTS (COLOUR/EXCLIT/LITCHR) → buoys with light
  characteristics ("Fl G 4s"); BCNLAT/BCNSPP for beacons
- BRIDGE (HORCLR/VERCLR) → bridge symbols with clearances (Mackinac!)
- WRECKS (CATWRK/VALSOU) → wreck marks ("Wk")
- FERWRT / RCRTCL → ferry routes / recommended tracks
- RECTRC/NAVLNE → range/recommended track lines (the RECTR in his popup)
- LNDARE/built-up + COALNE → shoreline/land tint under DEPARE
Effort split: data acquisition/parsing is mechanical (days); the graded
DEPARE shading + sounding placement + buoy/light symbology is the real
rendering project (weeks of evenings). Interim step: contours + soundings
only, shading next.

## Phase 3 — Michigan inland lakes, complete (DNR)
- Digital today: the state GIS Inland Lake Contours layer (what the app
  uses) covers only the lakes the state has digitized — e.g. near Delton,
  Gull/Long/Fish/Little Long have full sets; Reeds Lake (max ≈41 ft) and
  Fisk Lake (≈47 ft) in East Grand Rapids are in this class.
- Paper archive: DNR publishes scanned Lake Inventory Map PDFs for ~2,700
  of Michigan's 11,000+ inland lakes (per-county folders at
  www2.dnr.state.mi.us/.../Inland_Lake_Maps/<COUNTY>/). Each is a
  CROOKED_LAKE_V2-style job: download → georeference (the pipeline built
  for Upper Crooked generalizes; budget ~15–30 min of compute + QC per
  lake, batchable) → alpha-ink overlay immediately, vectorization later
  for favorites.
- Honest gap: lakes with no DNR survey at all (~8,000) have no published
  bathymetry anywhere. The app already says "coverage gap" for these and
  must keep saying so — never invent contours.

## Phase 4 — Grand River (best-effort, never a blocker — Andrew's call)
- NOAA covers the navigable lower river: chart/ENC 14933 (Grand Haven,
  incl. Spring Lake & Lower Grand River) and 14931 (Grand River, Dermo
  Bayou to Bass River). These arrive free with the Phase 2 ENC ingest.
- Above Bass River (Tallmadge / Lake Michigan Dr stretch and upstream):
  no published bathymetry exists — i-Boating itself draws a plain blue
  ribbon there. Documented gap; do not hunt further. If it ever matters,
  the only legitimate source would be a commissioned/local survey or
  USGS/MDOT bridge-crossing soundings, neither of which is a chart.

## Phase 5 — Everywhere else: full US ENC + open ocean
- Ingest the remaining NOAA ENC catalog (all districts; ~770 MB total)
  with the Phase 2 pipeline → all US coastal/Great Lakes waters at chart
  quality, including the general/overview cells.
- Beyond ENC coverage (open ocean): GEBCO_2026 Grid — free global
  15 arc-second (~450 m) terrain model (netCDF/GeoTIFF, gebco.net,
  subset downloads; public domain with attribution). Generate contours
  from the grid (marching squares) and sparse soundings from grid nodes
  at low zooms — this is what makes a random mid-ocean view show
  2,500–6,100 ft depths like Andrew's seamount screenshot. Honest label:
  much of the deep-ocean grid is satellite-altimetry PREDICTED, not
  surveyed (the companion TID grid says which cells are measured);
  display as "modeled ocean depth (GEBCO)", never as chart soundings.
- Canada/other coasts: CHS ENC is licensed (not free); GEBCO covers the
  water meanwhile. Revisit only if Andrew wants Canadian chart detail.

## Standing rules
- Primary sources only (NOAA, Michigan DNR/GIS, GEBCO). No scraping or
  bulk reuse of i-Boating/gpsnauticalcharts data or tiles.
- Every layer carries its source + vintage in the UI; estimates and
  modeled data are labeled as such; gaps are stated, never filled in.

## Dec 14 2026 phone-bug batch (v2.1.0)
- Startup centers on the device geolocation fix (was hard-coded Muskegon;
  geolocation only moved the boat marker). Denial/timeout = West Michigan
  fallback view + message; no fake position.
- Coverage-gap banner root cause: the focus check only credited state-GIS
  lines carrying a waterbody_id, so NOAA ENC contours inside Muskegon Lake
  never counted and it bannered a gap over its own chart. The check is now
  geometric (real in-lake line length, any source); paper-sheet lakes
  report survey_sheet instead of a gap; failed checks no longer banner.
- 0 ft shoreline outlines (ENC DEPCNT + inland) are no longer drawn as
  contours -- they were the only vector "lines" on Upper Crooked Lake.
- Crooked Lake sheet: the 1949 halftone bottom-type fills rendered as solid
  black blobs over the deep basins. Overlay alpha is now density-suppressed
  (data/dnr/clean_sheet_overlay.py): fills are a light tint, drawn contours
  stay readable. Registration is unchanged (main-basin median ~23 m, RMS
  ~88 m; marshy west arm worse) -- that offset is in the source sheet.
  Survey-sheet endpoint now requires >=20% overlap so the Lower sheet no
  longer slivers into Upper searches.
- Depth labels: zoom-scaled budget (spacing + gap + hard cap, longest /
  roundest lines first); soundings/seabed/navaid caps scale with zoom too.
- iOS search zoom: inputs are 16px (the actual auto-zoom trigger),
  viewport scale unlocked, keyboard dismissed on submit.
