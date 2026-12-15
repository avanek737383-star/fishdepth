"""Viewport bathymetry and lake-name search using Michigan's existing GIS provider."""
import json
import math
import re
import threading
import time
import os
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from water_boundaries import mask_features, inland_boundaries
from shapely.geometry import Point, shape as _shape
try:
    import enc_store
except Exception:  # ENC is an enhancement; the state-GIS path must never break
    enc_store = None

ROOT = 'https://gisagocss.state.mi.us/arcgis/rest/services/OpenData'
SOURCES = [(f'{ROOT}/elevation/MapServer/{i}', name) for i, name in enumerate(
    ['Lake Erie', 'Lake Michigan', 'Lake St. Clair', 'Saginaw Bay (Lake Huron)'])]
SOURCES.append((f'{ROOT}/hydro/MapServer/4', 'Michigan inland lakes'))
COVERAGE = ('Available surveys: NOAA ENC charts (surveyed chart data, stored locally) '
            'for the Great Lakes where charted -- contours, soundings, depth areas, '
            'seabed types, aids to navigation, bridge clearances, wrecks and charted '
            'routes all come from that same ENC store; Michigan state surveys for Lake '
            'Michigan, Lake Erie, Lake St. Clair, Saginaw Bay and surveyed Michigan '
            'inland lakes. Coverage has gaps; nothing is invented for missing areas.')
_cache = {}
_lock = threading.Lock()
_inflight = {}


def quantize_bbox(bbox):
    # Snap outward to a 0.01-degree grid so small pans reuse one cached,
    # coalesced computation instead of re-querying the state GIS every move.
    w, s_, e, n = map(float, bbox.split(','))
    q = 0.01
    w, s_ = math.floor(w / q) * q, math.floor(s_ / q) * q
    e, n = math.ceil(e / q) * q, math.ceil(n / q) * q
    return ','.join(str(round(v, 6)) for v in (w, s_, e, n))


def round_coords(coords):
    if coords and isinstance(coords[0], (float, int)):
        return [round(coords[0], 6), round(coords[1], 6)]
    return [round_coords(c) for c in coords]


def round_features(features):
    for f in features:
        geom = f.get('geometry')
        if geom and geom.get('coordinates'):
            geom['coordinates'] = round_coords(geom['coordinates'])
    return features


def request_json(url, params):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params),
                                 headers={'User-Agent': 'FishDepth/2.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=25) as response:
        data = json.load(response)
    if 'error' in data:
        raise RuntimeError(str(data['error']))
    return data


def validate_bbox(raw):
    values = [float(v) for v in raw.split(',')]
    if len(values) != 4 or not all(math.isfinite(v) for v in values):
        raise ValueError('bbox must contain four finite coordinates')
    w, s, e, n = values
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise ValueError('bbox must be west,south,east,north in geographic bounds')
    return ','.join(str(v) for v in values)


def query_all(url, params):
    # Object ID queries are not subject to ArcGIS's feature transfer limit.
    # Fetch every matching ID in small batches instead of silently losing the
    # remainder of a viewport after the server's 1000-feature cap.
    result = request_json(url + '/query', dict(params, f='json', returnIdsOnly='true'))
    ids = sorted(set(result.get('objectIds') or []))
    features = []
    def fetch_ids(batch):
        data = request_json(url + '/query', {
            'objectIds': ','.join(map(str, batch)), 'outFields': '*',
            'outSR': 4326, 'f': 'geojson', 'geometryPrecision': 6})
        if data.get('exceededTransferLimit') or len(data.get('features', [])) != len(batch):
            if len(batch) == 1:
                raise RuntimeError('Incomplete GIS feature response')
            mid = len(batch) // 2
            return fetch_ids(batch[:mid]) + fetch_ids(batch[mid:])
        return data.get('features', [])
    batches = [ids[start:start + 200] for start in range(0, len(ids), 200)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch_features in pool.map(fetch_ids, batches):
            features.extend(batch_features)
    return features


def _survey_sheet_at(center):
    """Registry DNR sheet covering this point, or None. Lakes with only a
    paper survey (e.g. Upper Crooked Lake) are covered by that sheet, not
    a coverage gap."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'data', 'dnr', 'survey_sheets.json')
        with open(path) as fh:
            registry = json.load(fh)
    except Exception:
        return None
    for sheet in registry:
        (sw_lat, sw_lon), (ne_lat, ne_lon) = sheet['bounds']
        if sw_lon <= center.x <= ne_lon and sw_lat <= center.y <= ne_lat:
            return sheet
    return None


def focused_lake_coverage(bbox, features, complete):
    """Describe the lake at the viewport center, even when neighbors have lines.

    This describes the current view, not an assertion about a whole-lake survey.
    Never turn a failed provider request into a coverage-gap claim.
    """
    if not complete:
        return None
    w, south, e, north = map(float, bbox.split(','))
    center = Point((w+e)/2, (south+north)/2)
    try:
        lakes = [(geom, props) for geom, props in inland_boundaries(bbox, query_all, ROOT)
                 if props.get('TYPE') == 'lake' and geom.covers(center)]
        if not lakes:
            return None
        lake_geom, props = min(lakes, key=lambda item: item[0].area)
        name = (props.get('NAME') or '').strip() or 'This lake'
        water_id = props.get('OBJECTID')
        # Credit ANY source whose lines physically lie inside this lake.
        # The old waterbody_id-only test never credited NOAA ENC contours
        # (they carry no state waterbody_id), so Muskegon Lake claimed a
        # coverage gap over hundreds of charted ENC lines inside it.
        # Require a real in-lake line length so a neighbor's line merely
        # touching the shoreline does not clear a genuine gap.
        has_contours = False
        for f in features:
            p = f.get('properties', {})
            if p.get('DEPTH_FT') is not None and p['DEPTH_FT'] <= 0:
                continue
            if water_id is not None and p.get('waterbody_id') == water_id:
                has_contours = True
                break
            try:
                inside = _shape(f['geometry']).intersection(lake_geom)
            except Exception:
                continue
            if inside.length > 0.0005:  # ~50 m of line inside the lake
                has_contours = True
                break
        if has_contours:
            return {'name': name, 'waterbody_id': water_id,
                    'status': 'surveyed_in_view', 'message': ''}
        sheet = _survey_sheet_at(center)
        if sheet:
            return {'name': name, 'waterbody_id': water_id,
                    'status': 'survey_sheet',
                    'message': (f"{name}: no digital contours exist for this lake; "
                                f"the historical DNR survey sheet is shown instead.")}
        return {'name': name, 'waterbody_id': water_id,
                'status': 'coverage_gap',
                'message': f'Coverage gap — {name}: no surveyed depth contours in this view from the current source. Neighboring waters may still show contours.'}
    except Exception:
        return {'status': 'unknown', 'message': 'Lake coverage check unavailable. Pan or reload to retry.'}


def contours(raw_bbox):
    bbox = quantize_bbox(validate_bbox(raw_bbox))
    now = time.monotonic()
    with _lock:
        cached = _cache.get(bbox)
        if cached and now - cached[0] < 3600:
            return cached[1]
        pending = _inflight.get(bbox)
        if pending is None:
            pending = threading.Event()
            _inflight[bbox] = pending
            owner = True
        else:
            owner = False
    if not owner:
        # An identical viewport is already being computed; share its result
        # instead of fanning out a duplicate set of provider queries.
        pending.wait(timeout=180)
        with _lock:
            cached = _cache.get(bbox)
        if cached:
            return cached[1]
    try:
        return _contours_compute(bbox)
    finally:
        with _lock:
            _inflight.pop(bbox, None)
        pending.set()


def _contours_compute(bbox):
    now = time.monotonic()
    params = {'where': '1=1', 'geometry': bbox, 'geometryType': 'esriGeometryEnvelope',
              'inSR': 4326, 'spatialRel': 'esriSpatialRelIntersects'}
    def load(source):
        url, name = source
        try:
            features = query_all(url, params)
            normalized = []
            for feature in features:
                p = feature.setdefault('properties', {})
                depth = p.get('DEPTH_FT', p.get('DEPTH'))
                if depth is None and p.get('DEPTH_M') is not None:
                    depth = float(p['DEPTH_M']) * 3.28084
                if depth is None or float(depth) <= 0 or not feature.get('geometry'):
                    # 0 ft features are shoreline outlines, not depth
                    # contours; drawing them duplicates the basemap shore
                    # (they were the only "lines" on Upper Crooked Lake).
                    continue
                p['DEPTH_FT'] = round(float(depth), 1)
                p['water'] = name
                p['source'] = url
                normalized.append(feature)
            raw_count = len(normalized)
            normalized = mask_features(normalized, name, bbox, query_all, ROOT)
            return normalized, {'name': name, 'url': url, 'count': len(normalized),
                                'survey_count': raw_count, 'boundary_clipped': True, 'status': 'ok'}
        except Exception as exc:
            return [], {'name': name, 'url': url, 'count': 0, 'status': 'error', 'error': str(exc)}
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        results = list(pool.map(load, SOURCES))
    sources = [status for _, status in results]
    enc = _enc_view(bbox)
    if enc is not None:
        # Local NOAA ENC data replaces the live state-GIS Great Lakes layers
        # (themselves derived from these surveys) wherever chart cells cover
        # the view; the state inland-lakes layer still runs alongside.
        great = {'Lake Erie', 'Lake Michigan', 'Lake St. Clair',
                 'Saginaw Bay (Lake Huron)'}
        kept = [f for fs, st in results if st['name'] not in great for f in fs]
        features = round_features(kept + enc['contours'])
        sources = [s for s in sources if s['name'] not in great]
        sources.append(enc['source_status'])
    else:
        features = round_features([f for fs, _ in results for f in fs])
    complete = all(s['status'] == 'ok' for s in sources)
    result = {'type': 'FeatureCollection', 'bbox': bbox, 'count': len(features),
              'features': features, 'sources': sources, 'complete': complete,
              'coverage': COVERAGE, 'status': 'ok' if features else 'no_coverage'}
    if not complete:
        result['status'] = 'partial' if features else 'unavailable'
    if enc is not None:
        result['depth_areas'] = enc['depth_areas']
        result['soundings'] = enc['soundings']
        result['soundings_total'] = enc['soundings_total']
        result['seabed'] = enc['seabed']
        result['navaids'] = enc['navaids']
        result['bridges'] = enc['bridges']
        result['wrecks'] = enc['wrecks']
        result['routes'] = enc['routes']
        result['enc_cells'] = enc['cells']
    else:
        result['depth_areas'] = []
        result['soundings'] = []
        result['soundings_total'] = 0
        result['seabed'] = []
        result['navaids'] = []
        result['bridges'] = []
        result['wrecks'] = []
        result['routes'] = []
        result['enc_cells'] = []
    result['focus_coverage'] = focused_lake_coverage(bbox, features, complete)
    # Never cache a failed provider response as a successful empty viewport.
    if complete and (result['focus_coverage'] or {}).get('status') != 'unknown':
        with _lock:
            if len(_cache) >= 256:
                _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
            _cache[bbox] = (now, result)
    return result


def _enc_view(bbox):
    """Local NOAA ENC data for this viewport, or None when no chart cell
    covers it (or the store is absent). Never raises: on any failure the
    caller falls back to the live state-GIS path unchanged."""
    if enc_store is None:
        return None
    try:
        cells = enc_store.cells_intersecting(bbox)
        if not cells:
            return None
        w, s, e, n = (float(v) for v in bbox.split(','))
        cap = 1200 if (e - w) > 0.5 else 2500
        present = {c['band'] for c in cells}
        ordered = [b for b in enc_store.band_preference(e - w) if b in present]
        if not ordered:
            return None
        # Prefer the finest suitable band that actually charts this view;
        # a harbour cell clipping one corner must not blank the open-lake
        # contours a coarser cell would have provided.
        band = ordered[0]
        enc_contours = areas = soundings = None
        total = 0
        for candidate in ordered:
            c_try = enc_store.query_contours(bbox, candidate)
            a_try = enc_store.query_depth_areas(bbox, candidate)
            s_try, t_try = enc_store.query_soundings(bbox, candidate, cap)
            if c_try or a_try or t_try:
                band, enc_contours, areas, soundings, total = (
                    candidate, c_try, a_try, s_try, t_try)
                break
        if enc_contours is None:
            enc_contours, areas, soundings, total = [], [], [], 0
        names = sorted({c['name'] for c in cells if c['band'] == band})
        return {'contours': enc_contours, 'depth_areas': areas,
                'soundings': soundings, 'soundings_total': total,
                'seabed': enc_store.query_seabed(bbox, band),
                'navaids': enc_store.query_navaids(bbox, band),
                'bridges': enc_store.query_bridges(bbox, ordered),
                'wrecks': enc_store.query_wrecks(bbox, band),
                'routes': enc_store.query_routes(bbox, band),
                'cells': names,
                'source_status': {'name': 'NOAA ENC (local)', 'count': len(enc_contours),
                                  'survey_count': len(enc_contours), 'status': 'ok',
                                  'band': band, 'cells': names}}
    except Exception:
        return None


def points(coords):
    if coords and isinstance(coords[0], (float, int)):
        yield coords
    else:
        for child in coords:
            yield from points(child)


def search_lakes(query):
    words = re.findall(r'[a-z0-9]+', query.lower())
    if not words or len(query) > 160:
        raise ValueError('Enter a lake or place name (up to 160 characters)')
    # The state calls Upper Crooked Lake simply "Crooked Lake". Search the
    # distinctive name, then rank full names, counties, and known local aliases.
    ignored = {'lake', 'lakes', 'upper', 'lower', 'north', 'south', 'east', 'west',
               'big', 'little', 'michigan', 'mi', 'in', 'near', 'county', 'delton'}
    names = [w for w in words if w not in ignored]
    if not names:
        names = [w for w in words if w not in {'lake', 'mi', 'michigan'}]
    if not names:
        return []
    term = names[0].upper()  # alphanumeric only: safe in SQL LIKE
    url = f'{ROOT}/hydro/MapServer/23'
    features = query_all(url, {'where': f"UPPER(NAME) LIKE '%{term}%' OR UPPER(LAKE_NAME) LIKE '%{term}%'"})
    results = []
    for f in features:
        p = f['properties']
        name = (p.get('NAME') or '').strip() or (p.get('LAKE_NAME') or '').strip()
        county = (p.get('COUNTY') or '').strip()
        aliases = ''
        if county.lower() == 'barry' and name.lower() == 'crooked lake':
            name = 'Upper Crooked Lake'
            aliases = 'Crooked Lake Delton'
        text = f'{name} {p.get("LAKE_NAME", "")} {county} county michigan mi {aliases}'.lower()
        if not all(w in text for w in names):
            continue
        pts = list(points(f['geometry']['coordinates']))
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bounds = [min(xs), min(ys), max(xs), max(ys)]
        results.append({'name': f'{name} — {county} County, Michigan',
                        'bbox': bounds, 'lat': (bounds[1]+bounds[3])/2,
                        'lon': (bounds[0]+bounds[2])/2, 'source': url,
                        '_score': sum(w in text for w in words)})
    exact = [r for r in results if r['_score'] == len(words)]
    if exact:
        results = exact
    results.sort(key=lambda r: (-r['_score'], r['name']))
    for r in results:
        r.pop('_score')
    return results[:20]
