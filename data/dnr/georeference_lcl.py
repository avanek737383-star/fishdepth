#!/usr/bin/env python3
"""Georeference the Michigan DNR 'Crooked Lake (Lower Part)' inventory sheet
(Institute for Fisheries Research; marginal survey & soundings Feb-Mar 1950;
417 acres) to the authoritative Hydrography Polygons shoreline for Lower
Crooked Lake (OBJECTID 48901), via a trimmed-ICP AFFINE fit.

Extraction differs from georeference_ucl.py: this sheet's lake interior is
mostly open (no halftone fill to blob-detect), and the map frame is too
broken in the scan to detect. The shoreline sample is the outer boundary
of the closed-ink union inside a hand-located ROI spanning the whole
mapped lake (25 px closing reconnects the drawn line). MERGES its entry
into survey_sheets.json (UCL entry preserved).
"""
import glob
import json
import math
import subprocess
import urllib.parse
import urllib.request

import cv2
import numpy as np
from shapely.geometry import LineString, Point, shape
from shapely.strtree import STRtree

BASE = "/home/avanek/marine-depth-fish/data/dnr"
PDF = f"{BASE}/CROOKED_LAKE.pdf"
ROOT = "https://gisagocss.state.mi.us/arcgis/rest/services/OpenData"
DPI = 200
OBJECTID = 48901

# ---------- 1. render ----------
subprocess.run(["pdftoppm", "-png", "-r", str(DPI), "-f", "1", "-l", "1", PDF, f"{BASE}/work-lcl"],
               check=True)
render = sorted(glob.glob(f"{BASE}/work-lcl*.png"))[0]
gray = cv2.imread(render, cv2.IMREAD_GRAYSCALE)
H, W = gray.shape
print(f"render {render}: {W}x{H}", flush=True)

# ---------- 2. authoritative GIS shoreline ----------
def fetch(url, params):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": "FishDepth-georef"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

data = fetch(ROOT + "/hydro/MapServer/17/query",
             {"where": f"OBJECTID={OBJECTID}", "outFields": "OBJECTID,NAME,TYPE",
              "outSR": 4326, "f": "geojson"})
gis = shape(data["features"][0]["geometry"])
if gis.geom_type == "MultiPolygon":
    gis = max(gis.geoms, key=lambda g: g.area)
ring = np.array(gis.exterior.coords)  # lon,lat
print("GIS polygon bounds:", gis.bounds, flush=True)

LAT0, LON0 = 42.473, -85.462
MX = 111320 * math.cos(math.radians(LAT0))
MY = 110540.0

def ll_to_m(pts):
    return np.column_stack([(pts[:, 0] - LON0) * MX, (pts[:, 1] - LAT0) * MY])

def m_to_ll(pts):
    return np.column_stack([pts[:, 0] / MX + LON0, pts[:, 1] / MY + LAT0])

gis_m = ll_to_m(ring)

# ---------- 3. shoreline samples from the sheet ----------
ink = (gray < 150).astype(np.uint8)
# Frame located from its surviving line fragments; inset cuts the strokes.
FX0, FY0, FX1, FY1 = 700, 550, 7150, 4750
roi = ink[FY0:FY1, FX0:FX1]
kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25))
closed = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, kernel, iterations=2)
cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
main = max(cnts, key=lambda c: abs(cv2.contourArea(c)))
shore_main = main[:, 0, :].astype(float)
shore_main[:, 0] += FX0
shore_main[:, 1] += FY0
shore_main = shore_main[::3]
print("main shoreline points:", len(shore_main), flush=True)

# ---------- 4. trimmed ICP affine fit (raster px -> meters) ----------
def fit_affine(src, dst):
    A = np.column_stack([src, np.ones(len(src))])
    sol, *_ = np.linalg.lstsq(A, dst, rcond=None)
    return sol.T  # 2x3

def apply_aff(M, pts):
    return pts @ M[:, :2].T + M[:, 2]

gis_linestring = LineString(gis_m)
dense_len = gis_linestring.length
dense_pts = np.array([gis_linestring.interpolate(d).coords[0]
                      for d in np.linspace(0, dense_len, int(dense_len / 4.0))])
dense_tree = STRtree([Point(p) for p in dense_pts])

def nearest_on_ring(pts):
    res = np.asarray(dense_tree.query_nearest([Point(p) for p in pts], all_matches=False))
    return dense_pts[res[1]]

def to_src(pts):
    out = pts.copy()
    out[:, 1] = H - out[:, 1]  # image y down -> math y up
    return out

def icp(M, src, iters, pct, cap):
    for it in range(iters):
        cur = apply_aff(M, src)
        dst = nearest_on_ring(cur)
        resid = np.linalg.norm(cur - dst, axis=1)
        keep = (resid <= np.percentile(resid, pct)) & (resid < cap)
        M_new = fit_affine(src[keep], dst[keep])
        shift = np.abs(M_new - M).max()
        M = M_new
        if shift < 1e-6:
            break
    return M

src_main = to_src(shore_main)
s0, s1 = src_main.min(0), src_main.max(0)
g0, g1 = gis_m.min(0), gis_m.max(0)
sc = float(((g1 - g0) / (s1 - s0)).mean())
M = np.array([[sc, 0, g0[0] - sc * s0[0]], [0, sc, g0[1] - sc * s0[1]]], float)
M = icp(M, src_main, 60, 80, 200)
cur = apply_aff(M, src_main)
resid = np.linalg.norm(cur - nearest_on_ring(cur), axis=1)
print(f"stage1 (main shore) RMS={np.sqrt((resid**2).mean()):.1f} m  median={np.median(resid):.1f} m", flush=True)

# Stage 2: consensus refit on main-shore inliers.
core = src_main[resid <= 60]
print(f"stage2 core points: {len(core)} of {len(src_main)}", flush=True)
M = icp(M, core, 40, 85, 200)
cur = apply_aff(M, src_main)
resid = np.linalg.norm(cur - nearest_on_ring(cur), axis=1)
cur_c = apply_aff(M, core)
resid_core = np.linalg.norm(cur_c - nearest_on_ring(cur_c), axis=1)
print(f"final main-shore RMS={np.sqrt((resid**2).mean()):.1f} m  median={np.median(resid):.1f} m  core median={np.median(resid_core):.1f} m", flush=True)

# ---------- 5. check plot (cv2) ----------
S = 900
plot = np.full((S, S, 3), 255, np.uint8)
allm = np.vstack([gis_m, apply_aff(M, src_main)])
lo, hi = allm.min(0), allm.max(0)
span = (hi - lo).max()
def to_plot(pts):
    x = ((pts[:, 0] - lo[0]) / span * (S - 40) + 20).astype(int)
    y = (S - 20 - (pts[:, 1] - lo[1]) / span * (S - 40)).astype(int)
    return np.column_stack([x, y])
cv2.polylines(plot, [to_plot(gis_m).reshape(-1, 1, 2)], True, (255, 0, 0), 2)
for p in to_plot(apply_aff(M, src_main))[::7]:
    cv2.circle(plot, tuple(p), 2, (0, 0, 255), -1)
cv2.imwrite("/tmp/lcl_georef_check.png", plot)
print("check plot -> /tmp/lcl_georef_check.png", flush=True)

# ---------- 6. warp sheet to a north-up alpha-ink overlay ----------
Minv = np.linalg.inv(np.vstack([M, [0, 0, 1]]))[:2]  # meters -> px (y-up space)
margin = 60.0
gx0, gy0 = gis_m.min(0) - margin
gx1, gy1 = gis_m.max(0) + margin
res_m = 2.0
ow, oh = int((gx1 - gx0) / res_m), int((gy1 - gy0) / res_m)
xs = gx0 + (np.arange(ow) + 0.5) * res_m
ys = gy1 - (np.arange(oh) + 0.5) * res_m
XX, YY = np.meshgrid(xs, ys)
pts_m = np.column_stack([XX.ravel(), YY.ravel()])
tmp = pts_m @ Minv[:, :2].T + Minv[:, 2]
mapx = tmp[:, 0].reshape(oh, ow).astype(np.float32)
mapy = (H - tmp[:, 1]).reshape(oh, ow).astype(np.float32)
sampled = cv2.remap(gray, mapx, mapy, cv2.INTER_LINEAR, borderValue=255)
alpha = np.clip((250 - sampled.astype(float)) / 250.0, 0, 1) ** 0.65
rgba = np.zeros((oh, ow, 4), np.uint8)
rgba[..., 0], rgba[..., 1], rgba[..., 2] = 12, 26, 38
rgba[..., 3] = (alpha * 255).astype(np.uint8)
out_png = f"{BASE}/lcl_sheet_overlay.png"
cv2.imwrite(out_png, cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
sw = m_to_ll(np.array([[gx0, gy0]]))[0]
ne = m_to_ll(np.array([[gx1, gy1]]))[0]
entry = {
    "id": "lower-crooked-lake-dnr",
    "name": "Lower Crooked Lake - DNR survey sheet",
    "lake": "Lower Crooked Lake",
    "county": "Barry",
    "image": "/sheets/lcl_sheet_overlay.png",
    "bounds": [[float(sw[1]), float(sw[0])], [float(ne[1]), float(ne[0])]],
    "source": "Michigan DNR / Institute for Fisheries Research Lake Inventory Map, Crooked Lake (Lower Part); marginal survey & soundings Feb-Mar 1950 (417 acres)",
    "fit_rms_m": round(float(np.sqrt((resid ** 2).mean())), 1),
    "fit_median_m": round(float(np.median(resid)), 1),
    "fit_core_median_m": round(float(np.median(resid_core)), 1),
    "note": "Historical surveyed contours as drawn on the DNR sheet; the state's digital Inland Lake Contours layer has no vector contours for this lake. Registration is anchored to the best-agreeing shoreline reaches; marsh edges, inlets and the 1950 sheet's north-east basin shore differ in detail from the modern shoreline, and the modern hydrography polygon also takes in marsh water the 1950 survey drew as shore.",
}
reg_path = f"{BASE}/survey_sheets.json"
registry = json.load(open(reg_path))
registry = [e for e in registry if e["id"] != entry["id"]] + [entry]
with open(reg_path, "w") as f:
    json.dump(registry, f, indent=1)
print("overlay ->", out_png, rgba.shape, "bounds:", entry["bounds"], flush=True)
