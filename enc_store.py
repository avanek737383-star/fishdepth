"""Local NOAA ENC (S-57) store for FishDepth Phase 2.

Built by ingest_enc.py from NOAA's Michigan ENC package (public domain,
charts.noaa.gov). Stores DEPCNT contours, DEPARE depth areas, SOUNDG
soundings, SBDARE seabed areas, aids to navigation (BOYLAT/BOYSPP buoys,
BCNLAT/BCNSPP beacons, LIGHTS), BRIDGE clearances, WRECKS and route lines
(FERWRT/RCRTCL/RECTRC/NAVLNE) in SQLite with RTree bbox indexes, keyed by
cell and navigational usage band (2 overview .. 6 berthing). All depths
and clearances are stored in FEET (converted from ENC metres at ingest).
This is surveyed chart data -- nothing here is modeled or interpolated.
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


# ---------------------------------------------------------------------------
# S-57 attribute decoding (pure helpers; unit-tested in test_enc_store.py)
# ---------------------------------------------------------------------------

# NATSUR (nature of surface) codes -> chart words.
NATSUR = {1: 'mud', 2: 'clay', 3: 'silt', 4: 'sand', 5: 'stone',
          6: 'gravel', 7: 'pebbles', 8: 'cobbles', 9: 'rock', 11: 'lava',
          14: 'coral', 17: 'shells', 18: 'boulders'}

# COLOUR codes -> names.
COLOURS = {1: 'white', 2: 'black', 3: 'red', 4: 'green', 5: 'blue',
           6: 'yellow', 7: 'grey', 8: 'brown', 9: 'amber', 10: 'violet',
           11: 'orange', 12: 'magenta', 13: 'pink'}

# COLOUR codes -> chart abbreviations used in light characteristics.
LIGHT_COLOUR_ABBR = {1: 'W', 3: 'R', 4: 'G', 5: 'Bu', 6: 'Y', 9: 'Am',
                     11: 'Or'}

# LITCHR (light characteristic) codes -> chart abbreviations. Codes outside
# this well-established set compose without a rhythm prefix (colour and
# period only) rather than guessing an abbreviation.
LITCHR = {1: 'F', 2: 'Fl', 3: 'LFl', 4: 'Q', 5: 'VQ', 6: 'UQ', 7: 'Iso',
          8: 'Oc', 9: 'IQ', 10: 'IVQ', 11: 'IUQ', 12: 'Mo', 13: 'FFl',
          25: 'Q+LFl', 26: 'VQ+LFl', 28: 'UQ+LFl', 29: 'Al'}

# CATWRK (category of wreck) codes -> chart words.
CATWRK = {1: 'non-dangerous wreck', 2: 'dangerous wreck',
          3: 'distributed remains of wreck', 4: 'wreck showing mast',
          5: 'wreck showing hull'}


def parse_code_list(value):
    """Normalize an S-57 list attribute to a list of ints.

    GDAL's S-57 driver returns list attributes as Python lists of strings
    (['4', '2']); other paths give '(4,2)', '4' or a bare int.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = value
    elif isinstance(value, (int, float)):
        items = [value]
    else:
        items = str(value).strip('() ').split(',')
    codes = []
    for item in items:
        try:
            codes.append(int(str(item).strip()))
        except (TypeError, ValueError):
            continue
    return codes


def natsur_label(codes):
    """Seabed label from NATSUR codes, e.g. [4] -> 'sand', [4, 2] ->
    'sand/clay'. Unknown codes are skipped; no codes -> ''."""
    words = [NATSUR[c] for c in codes if c in NATSUR]
    return '/'.join(words)


def light_characteristic(litchr, colours, siggrp, sigper):
    """Compose a chart light characteristic, e.g. 'Fl(2) G 6s'.

    litchr: LITCHR code (int or None); colours: COLOUR code list;
    siggrp: SIGGRP string like '(2)', '(2+1)', '(A)' -- '(1)', '()' and
    empty groups are omitted as charts do; sigper: period in seconds.
    Returns '' when there is nothing meaningful to show.
    """
    parts = []
    if isinstance(litchr, str) and litchr.strip().isdigit():
        litchr = int(litchr.strip())
    rhythm = LITCHR.get(litchr) if isinstance(litchr, int) else None
    if rhythm:
        group = (siggrp or '').strip()
        if group and group not in ('(1)', '()'):
            rhythm += group if group.startswith('(') else f'({group})'
        parts.append(rhythm)
    abbr = ''.join(LIGHT_COLOUR_ABBR[c] for c in colours
                   if c in LIGHT_COLOUR_ABBR)
    if abbr:
        parts.append(abbr)
    elif colours:
        names = [COLOURS[c] for c in colours if c in COLOURS]
        if names:
            parts.append('/'.join(names))
    if sigper:
        period = float(sigper)
        parts.append(f'{period:g}s')
    return ' '.join(parts)


# ---------------------------------------------------------------------------
# Store access
# ---------------------------------------------------------------------------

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


def _has_table(conn, table):
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name=?", (table,)).fetchone()[0] > 0
    except sqlite3.Error:
        return False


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
        if not _has_table(conn, table):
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
        if not r['depth_ft'] or r['depth_ft'] <= 0:
            continue  # 0 ft DEPCNT is the charted shoreline, not a contour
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


def query_seabed(bbox, band):
    """SBDARE seabed areas with their NATSUR label (label-only rendering:
    the frontend places the label at the polygon centroid)."""
    rows = _rtree_query('seabed', 'idx_seabed', bbox, band,
                        't.label, t.geom')
    features = []
    for r in rows:
        if not r['label']:
            continue
        features.append({
            'type': 'Feature', 'id': f"enc-b-{r['id']}",
            'properties': {'LABEL': r['label'],
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': json.loads(r['geom'])})
    return features


def _point_features(rows, prefix, props_fn):
    """Build point GeoJSON features, dropping cross-cell duplicates of the
    same physical object (same kind/name at the same rounded position can
    appear in two overlapping cells of one band)."""
    features = []
    seen = set()
    for r in rows:
        props = props_fn(r)
        key = (r['lon'], r['lat'], props.get('KIND'), props.get('NAME'))
        if key in seen:
            continue
        seen.add(key)
        features.append({
            'type': 'Feature', 'id': f"{prefix}-{r['id']}",
            'properties': props,
            'geometry': {'type': 'Point',
                         'coordinates': [round(r['lon'], 6),
                                         round(r['lat'], 6)]}})
    return features


def query_navaids(bbox, band, cap=4000):
    """Buoys, beacons and lights (LIGHTS merged onto their aid at ingest
    where co-located; unmatched lights are their own features). Capped
    with the same deterministic stride sampling as soundings."""
    rows = _rtree_query('navaids', 'idx_navaids', bbox, band,
                        't.kind, t.name, t.colour_name, t.light, t.lon, t.lat')
    rows.sort(key=lambda r: r['id'])
    if len(rows) > cap:
        stride = -(-len(rows) // cap)
        rows = rows[::stride]

    def props(r):
        return {'KIND': r['kind'], 'NAME': r['name'],
                'COLOUR': r['colour_name'], 'LIGHT': r['light'],
                'source': f"enc:{r['cell']}", 'enc_cell': r['cell']}
    return _point_features(rows, 'enc-n', props)


def query_wrecks(bbox, band, cap=2000):
    """Wreck points. CATWRK 2 (dangerous) is flagged for the frontend."""
    rows = _rtree_query('wrecks', 'idx_wrecks', bbox, band,
                        't.catwrk, t.catwrk_label, t.valsou_ft, t.lon, t.lat')
    rows.sort(key=lambda r: r['id'])
    if len(rows) > cap:
        stride = -(-len(rows) // cap)
        rows = rows[::stride]

    def props(r):
        return {'KIND': 'wreck', 'NAME': r['catwrk_label'],
                'CATWRK': r['catwrk'], 'DANGEROUS': r['catwrk'] == 2,
                'VALSOU_FT': r['valsou_ft'],
                'source': f"enc:{r['cell']}", 'enc_cell': r['cell']}
    return _point_features(rows, 'enc-w', props)


def query_bridges(bbox, bands):
    """Bridge features merged across the given bands. The same bridge is
    charted in several bands' cells, and the clearance attributes are not
    carried by every band's copy (the Mackinac Bridge's band-5 feature has
    no VERCLR/HORCLR; the band-2/4 copies do), so dedupe by name + rounded
    centroid and prefer a copy that carries clearances, then the finest
    band. Bridges are few, so no cap is needed."""
    best = {}
    for band in bands:
        rows = _rtree_query('bridges', 'idx_bridges', bbox, band,
                            't.name, t.verclr_ft, t.horclr_ft, t.clon, '
                            't.clat, t.geom')
        for r in rows:
            key = ((r['name'] or '').strip().lower(),
                   round(r['clon'], 3), round(r['clat'], 3))
            score = (r['verclr_ft'] is not None, r['horclr_ft'] is not None,
                     band)
            if key not in best or score > best[key][0]:
                best[key] = (score, r)
    features = []
    for _, r in best.values():
        features.append({
            'type': 'Feature', 'id': f"enc-br-{r['id']}",
            'properties': {'NAME': r['name'], 'VERCLR_FT': r['verclr_ft'],
                           'HORCLR_FT': r['horclr_ft'],
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': json.loads(r['geom'])})
    return features


def query_routes(bbox, band):
    """Ferry routes, recommended tracks and navigation lines."""
    rows = _rtree_query('routes', 'idx_routes', bbox, band,
                        't.kind, t.name, t.geom')
    features = []
    for r in rows:
        features.append({
            'type': 'Feature', 'id': f"enc-r-{r['id']}",
            'properties': {'KIND': r['kind'], 'NAME': r['name'],
                           'source': f"enc:{r['cell']}",
                           'enc_cell': r['cell']},
            'geometry': json.loads(r['geom'])})
    return features


def stats():
    with _lock:
        conn = _connect()
        if conn is None:
            return None
        out = {}
        for table in ('cells', 'contours', 'depth_areas', 'soundings',
                      'seabed', 'navaids', 'bridges', 'wrecks', 'routes'):
            if _has_table(conn, table):
                out[table] = conn.execute(
                    f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        return out
