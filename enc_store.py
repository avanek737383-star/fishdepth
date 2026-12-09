"""Local NOAA ENC (S-57) store for FishDepth Phase 2.

Built by ingest_enc.py from NOAA's Michigan ENC package (public domain,
charts.noaa.gov). Stores DEPCNT contours, DEPARE depth areas and SOUNDG
soundings in SQLite with RTree bbox indexes, keyed by cell and navigational
usage band (2 overview .. 6 berthing). All depths are stored in FEET
(converted from ENC metres at ingest). This is surveyed chart data --
nothing here is modeled or interpolated.
"""
import json
import os
import sqlite3
import threading

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       'data', 'enc', 'enc.db')
_lock = threading.Lock()
_conn = None

# Preferred band order by viewport width in degrees of longitude: small
# viewports want the finest-scale (harbour/berthing) cells, wide views the
# approach/coastal/overview cells -- the same way a navigator picks charts.
_BAND_PREF = [(0.25, [6, 5, 4, 3, 2]),
              (0.9, [5, 4, 6, 3, 2]),
              (2.6, [4, 3, 5, 2, 6]),
              (float('inf'), [3, 2, 4, 5, 6])]


def _connect():
    global _conn
    if _conn is None:
        if not os.path.exists(DB_PATH):
            return None
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            has = conn.execute(
                "SELECT COUNT(*) FROM cells").fetchone()[0]
        except sqlite3.Error:
            conn.close()
            return None
        if not has:
            conn.close()
            return None
        _conn = conn
    return _conn


def available():
    with _lock:
        return _connect() is not None


def cells_intersecting(bbox):
    """bbox is 'w,s,e,n'. Returns list of cell dicts overlapping it."""
    with _lock:
        conn = _connect()
        if conn is None:
            return []
        w, s, e, n = (float(v) for v in bbox.split(','))
        rows = conn.execute(
            'SELECT name, band, minlon, minlat, maxlon, maxlat FROM cells '
            'WHERE minlon <= ? AND maxlon >= ? AND minlat <= ? AND maxlat >= ?',
            (e, w, n, s)).fetchall()
        return [dict(r) for r in rows]


def band_preference(width):
    """Ordered band preference for a viewport of this width (degrees)."""
    for limit, pref in _BAND_PREF:
        if width <= limit:
            return pref
    return _BAND_PREF[-1][1]


def choose_band(bbox, cells):
    """Pick the navigational band to serve for this viewport."""
    if not cells:
        return None
    w, s, e, n = (float(v) for v in bbox.split(','))
    present = {c['band'] for c in cells}
    for band in band_preference(e - w):
        if band in present:
            return band
    return None


def _rtree_query(table, idx, bbox, band, extra_cols):
    with _lock:
        conn = _connect()
        if conn is None:
            return []
        w, s, e, n = (float(v) for v in bbox.split(','))
        rows = conn.execute(
            f'SELECT t.id, t.cell, {extra_cols} FROM {table} t '
            f'JOIN {idx} r ON r.id = t.id '
            'WHERE t.band = ? AND r.minlon <= ? AND r.maxlon >= ? '
            'AND r.minlat <= ? AND r.maxlat >= ?',
            (band, e, w, n, s)).fetchall()
        return [dict(r) for r in rows]


def query_contours(bbox, band):
    rows = _rtree_query('contours', 'idx_contours', bbox, band,
                        't.depth_ft, t.geom')
    features = []
    for r in rows:
        features.append({
            'type': 'Feature', 'id': f"enc-c-{r['id']}",
            'properties': {'DEPTH_FT': r['depth_ft'],
                           'water': f"NOAA ENC {r['cell']}",
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': json.loads(r['geom'])})
    return features


def query_depth_areas(bbox, band):
    rows = _rtree_query('depth_areas', 'idx_depth_areas', bbox, band,
                        't.drval1_ft, t.drval2_ft, t.geom')
    features = []
    for r in rows:
        features.append({
            'type': 'Feature', 'id': f"enc-a-{r['id']}",
            'properties': {'DRVAL1_FT': r['drval1_ft'],
                           'DRVAL2_FT': r['drval2_ft'],
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': json.loads(r['geom'])})
    return features


def query_soundings(bbox, band, cap=2500):
    """Point soundings in feet. When the viewport holds more than cap,
    sample deterministically (stable stride over id order) so repeated
    loads of the same view show the same subset."""
    with _lock:
        conn = _connect()
        if conn is None:
            return [], 0
        w, s, e, n = (float(v) for v in bbox.split(','))
        total = conn.execute(
            'SELECT COUNT(*) FROM soundings t JOIN idx_soundings r ON r.id = t.id '
            'WHERE t.band = ? AND r.minlon <= ? AND r.maxlon >= ? '
            'AND r.minlat <= ? AND r.maxlat >= ?', (band, e, w, n, s)).fetchone()[0]
        if not total:
            return [], 0
        stride = max(1, -(-total // cap))  # ceil
        rows = conn.execute(
            'SELECT t.id, t.cell, t.lon, t.lat, t.depth_ft FROM soundings t '
            'JOIN idx_soundings r ON r.id = t.id '
            'WHERE t.band = ? AND r.minlon <= ? AND r.maxlon >= ? '
            'AND r.minlat <= ? AND r.maxlat >= ? AND t.id % ? = 0 '
            'ORDER BY t.id', (band, e, w, n, s, stride)).fetchall()
        features = [{
            'type': 'Feature', 'id': f"enc-s-{r['id']}",
            'properties': {'DEPTH_FT': r['depth_ft'],
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': {'type': 'Point',
                         'coordinates': [round(r['lon'], 6), round(r['lat'], 6)]}}
            for r in rows]
        return features, total


def stats():
    with _lock:
        conn = _connect()
        if conn is None:
            return None
        out = {}
        for table in ('cells', 'contours', 'depth_areas', 'soundings'):
            out[table] = conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        return out
