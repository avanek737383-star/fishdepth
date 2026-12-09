#!/usr/bin/env python3
"""Georeference the Michigan DNR 'Crooked Lake (Upper Part)' inventory sheet
(Institute for Fisheries Research, surveys 1949 / inventory 1963) to the
authoritative Hydrography Polygons shoreline for Upper Crooked Lake
(OBJECTID 48673), via a trimmed-ICP AFFINE fit (absorbs paper stretch in the
hand-drawn sheet) of the sheet's shoreline blob to the GIS polygon.
Outputs a north-up, alpha-ink overlay PNG and a registry JSON with the exact
overlay bounds and fit accuracy.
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
PDF = f"{BASE}/CROOKED_LAKE_V2.pdf"
ROOT = "https://gisagocss.state.mi.us/arcgis/rest/services/OpenData"
DPI = 200

# ---------- 1. render ----------
subprocess.run(["pdftoppm", "-png", "-r", str(DPI), "-f", "1", "-l", "1", PDF, f"{BASE}/work"],
               check=True)
render = sorted(glob.glob(f"{BASE}/work*.png"))[0]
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
             {"where": "OBJECTID=48673", "outFields": "OBJECTID,NAME,TYPE",
              "outSR": 4326, "f": "geojson"})
gis = shape(data["features"][0]["geometry"])
if gis.geom_type == "MultiPolygon":
    gis = max(gis.geoms, key=lambda g: g.area)
ring = np.array(gis.exterior.coords)  # lon,lat
print("GIS polygon bounds:", gis.bounds, flush=True)

LAT0, LON0 = 42.49, -85.4297
MX = 111320 * math.cos(math.radians(LAT0))
MY = 110540.0

def ll_to_m(pts):
    return np.column_stack([(pts[:, 0] - LON0) * MX, (pts[:, 1] - LAT0) * MY])

def m_to_ll(pts):
    return np.column_stack([pts[:, 0] / MX + LON0, pts[:, 1] / MY + LAT0])

gis_m = ll_to_m(ring)

# ---------- 3. extract the lake blob from the sheet ----------
ink = (gray < 150).astype(np.uint8)
cnts, _ = cv2.findContours(ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
frame = max(cnts, key=cv2.contourArea)
fx, fy, fw, fh = cv2.boundingRect(frame)
print("frame bbox:", fx, fy, fw, fh, flush=True)
inset = 6
roi = ink[fy + inset: fy + fh - inset, fx + inset: fx + fw - inset]
kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
closed = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, kernel, iterations=2)
n, labels, stats, cents = cv2.connectedComponentsWithStats(closed, 8)
order = np.argsort(-stats[:, cv2.CC_STAT_AREA])
lake_label = None
for lab in order[1:]:
    x, y, w, h, a = stats[lab]
    if a > 0.08 * roi.size and w > 0.3 * roi.shape[1] and h > 0.3 * roi.shape[0]:
        lake_label = lab
        break
if lake_label is None:
    lake_label = order[1]
print("lake component area px:", stats[lake_label][cv2.CC_STAT_AREA], flush=True)
mask = (labels == lake_label).astype(np.uint8)
# undo part of the closing dilation so the outline hugs the drawn shoreline
mask = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
shore = max(cnts, key=cv2.contourArea)[:, 0, :].astype(float)
shore[:, 0] += fx + inset
shore[:, 1] += fy + inset
shore = shore[::3]
print("shoreline points:", len(shore), flush=True)

# ---------- 4. trimmed ICP affine fit (raster px -> meters) ----------
def fit_affine(src, dst):
    A = np.column_stack([src, np.ones(len(src))])
    sol, *_ = np.linalg.lstsq(A, dst, rcond=None)
    return sol.T  # 2x3

def apply_aff(M, pts):
    return pts @ M[:, :2].T + M[:, 2]

src = shore.copy()
src[:, 1] = H - src[:, 1]  # image y down -> math y up
s0, s1 = src.min(0), src.max(0)
g0, g1 = gis_m.min(0), gis_m.max(0)
sc = float(((g1 - g0) / (s1 - s0)).mean())
M = np.array([[sc, 0, g0[0] - sc * s0[0]], [0, sc, g0[1] - sc * s0[1]]], float)

gis_linestring = LineString(gis_m)
dense_len = gis_linestring.length
dense_pts = np.array([gis_linestring.interpolate(d).coords[0]
                      for d in np.linspace(0, dense_len, int(dense_len / 4.0))])
dense_tree = STRtree([Point(p) for p in dense_pts])

def nearest_on_ring(pts):
    res = np.asarray(dense_tree.query_nearest([Point(p) for p in pts], all_matches=False))
    return dense_pts[res[1]]

for it in range(60):
    cur = apply_aff(M, src)
    dst = nearest_on_ring(cur)
    resid = np.linalg.norm(cur - dst, axis=1)
    keep = (resid <= np.percentile(resid, 80)) & (resid < 200)
    M_new = fit_affine(src[keep], dst[keep])
    shift = np.abs(M_new - M).max()
    M = M_new
    if it % 10 == 0:
        print(f"  icp {it}: rms={np.sqrt((resid**2).mean()):.1f} m kept={keep.sum()}", flush=True)
    if shift < 1e-6:
        break

cur = apply_aff(M, src)
dst = nearest_on_ring(cur)
resid = np.linalg.norm(cur - dst, axis=1)
det = np.linalg.det(M[:, :2])
print(f"stage1 ICP iters={it} det={det:.5f} (isotropic scale ~{math.sqrt(abs(det)):.4f} m/px)", flush=True)
print(f"stage1 residual RMS={np.sqrt((resid**2).mean()):.1f} m  median={np.median(resid):.1f} m  p90={np.percentile(resid, 90):.1f} m", flush=True)

# Stage 2: consensus refit on stage-1 inliers only. The 1949 sheet's marshy
# west arm and the causeway-clipped north shore disagree with the modern
# hydrography polygon; the main basin (where the surveyed contours are) is
# well defined on both, so anchor the registration there.
core = src[resid <= 60]
print(f"stage2 core points: {len(core)} of {len(src)}", flush=True)
for it in range(40):
    cur_c = apply_aff(M, core)
    dst_c = nearest_on_ring(cur_c)
    resid_c = np.linalg.norm(cur_c - dst_c, axis=1)
    keep_c = resid_c <= np.percentile(resid_c, 85)
    M_new = fit_affine(core[keep_c], dst_c[keep_c])
    shift = np.abs(M_new - M).max()
    M = M_new
    if shift < 1e-6:
        break
cur = apply_aff(M, src)
dst = nearest_on_ring(cur)
resid = np.linalg.norm(cur - dst, axis=1)
cur_c = apply_aff(M, core)
resid_core = np.linalg.norm(cur_c - nearest_on_ring(cur_c), axis=1)
print(f"stage2 iters={it} core median={np.median(resid_core):.1f} m  core p90={np.percentile(resid_core, 90):.1f} m", flush=True)
print(f"final overall residual RMS={np.sqrt((resid**2).mean()):.1f} m  median={np.median(resid):.1f} m", flush=True)

# ---------- 5. check plot (cv2) ----------
S = 900
plot = np.full((S, S, 3), 255, np.uint8)
allm = np.vstack([gis_m, cur])
lo, hi = allm.min(0), allm.max(0)
span = (hi - lo).max()
def to_plot(pts):
    x = ((pts[:, 0] - lo[0]) / span * (S - 40) + 20).astype(int)
    y = (S - 20 - (pts[:, 1] - lo[1]) / span * (S - 40)).astype(int)
    return np.column_stack([x, y])
cv2.polylines(plot, [to_plot(gis_m).reshape(-1, 1, 2)], True, (255, 0, 0), 2)
for p in to_plot(cur)[::7]:
    cv2.circle(plot, tuple(p), 2, (0, 0, 255), -1)
cv2.imwrite("/tmp/ucl_georef_check.png", plot)
print("check plot -> /tmp/ucl_georef_check.png", flush=True)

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
out_png = f"{BASE}/ucl_sheet_overlay.png"
cv2.imwrite(out_png, cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
sw = m_to_ll(np.array([[gx0, gy0]]))[0]
ne = m_to_ll(np.array([[gx1, gy1]]))[0]
registry = [{
    "id": "upper-crooked-lake-dnr",
    "name": "Upper Crooked Lake - DNR survey sheet",
    "lake": "Upper Crooked Lake",
    "county": "Barry",
    "image": "/sheets/ucl_sheet_overlay.png",
    "bounds": [[float(sw[1]), float(sw[0])], [float(ne[1]), float(ne[0])]],
    "source": "Michigan DNR / Institute for Fisheries Research Lake Inventory Map, Crooked Lake (Upper Part); marginal survey & soundings 1949, inventory 1963",
    "fit_rms_m": round(float(np.sqrt((resid ** 2).mean())), 1),
    "fit_median_m": round(float(np.median(resid)), 1),
    "fit_core_median_m": round(float(np.median(resid_core)), 1),
    "note": "Historical surveyed contours (5 ft interval) as drawn on the DNR sheet; the state's digital Inland Lake Contours layer has no vector contours for this lake. Registration is anchored to the main-basin shoreline; the marshy west arm of the 1949 drawing differs from the modern shoreline.",
}]
with open(f"{BASE}/survey_sheets.json", "w") as f:
    json.dump(registry, f, indent=1)
print("overlay ->", out_png, rgba.shape, "bounds:", registry[0]["bounds"], flush=True)
