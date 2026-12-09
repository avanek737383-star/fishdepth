#!/usr/bin/env python3
"""Ingest NOAA ENC (S-57) cells into FishDepth's local store (enc_store.py).

Source: NOAA Michigan ENC package (MI_ENCs.zip from charts.noaa.gov,
public domain US federal work), extracted under data/enc/MI_ENCs/.
Extracts, per cell: DEPCNT (VALDCO), DEPARE (DRVAL1/DRVAL2), SOUNDG point
depths, SBDARE seabed areas (NATSUR label), aids to navigation (BOYLAT /
BOYSPP buoys, BCNLAT / BCNSPP beacons, LIGHTS -- a light is merged onto a
co-located aid in the same cell when one is within 50 m, otherwise it is
stored as its own point), BRIDGE clearances (VERCLR/HORCLR), WRECKS
(CATWRK/VALSOU) and route lines (FERWRT / RCRTCL / RECTRC / NAVLNE).
ENC stores metres; depths and clearances are converted to FEET here.
Geometries are rounded to 6 dp. Builds data/enc/enc.db atomically
(writes enc.db.tmp, renames on success).

Usage: python3 ingest_enc.py [enc_root]   (default data/enc/MI_ENCs/ENC_ROOT)
"""
import glob
import json
import math
import os
import sqlite3
import sys

from osgeo import ogr

import enc_store

BASE = os.path.dirname(os.path.abspath(__file__))
FT = 3.28084

SCHEMA = """
CREATE TABLE cells (name TEXT PRIMARY KEY, band INTEGER,
                    minlon REAL, minlat REAL, maxlon REAL, maxlat REAL);
CREATE TABLE contours (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                       depth_ft REAL, geom TEXT);
CREATE TABLE depth_areas (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                          drval1_ft REAL, drval2_ft REAL, geom TEXT);
CREATE TABLE soundings (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                        lon REAL, lat REAL, depth_ft REAL);
CREATE TABLE seabed (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                     label TEXT, geom TEXT);
CREATE TABLE navaids (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                      kind TEXT, name TEXT, colour_name TEXT, light TEXT,
                      lon REAL, lat REAL);
CREATE TABLE bridges (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                      name TEXT, verclr_ft REAL, horclr_ft REAL,
                      clon REAL, clat REAL, geom TEXT);
CREATE TABLE wrecks (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                     catwrk INTEGER, catwrk_label TEXT, valsou_ft REAL,
                     lon REAL, lat REAL);
CREATE TABLE routes (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                     kind TEXT, name TEXT, geom TEXT);
CREATE VIRTUAL TABLE idx_contours USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_depth_areas USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_soundings USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_seabed USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_navaids USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_bridges USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_wrecks USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_routes USING rtree(id, minlon, maxlon, minlat, maxlat);
"""

# Route layer -> stored kind. FERWRT and RCRTCL exist in the S-57 spec and
# in other districts' packages; the Michigan package happens to chart its
# ferry/track lines as RECTRC/NAVLNE only (0 FERWRT/RCRTCL features).
ROUTE_LAYERS = [('FERWRT', 'ferry'), ('RCRTCL', 'recommended'),
                ('RECTRC', 'track'), ('NAVLNE', 'navline')]

AID_LAYERS = [('BOYLAT', 'buoy'), ('BOYSPP', 'buoy'),
              ('BCNLAT', 'beacon'), ('BCNSPP', 'beacon')]

LIGHT_MERGE_RADIUS_M = 50.0


def round_coords(coords):
    if coords and isinstance(coords[0], (float, int)):
        return [round(coords[0], 6), round(coords[1], 6)]
    return [round_coords(c) for c in coords]


def geom_geojson(geom):
    if geom is None:
        return None, None
    data = json.loads(geom.ExportToJson())
    if not data.get('coordinates'):
        return None, None
    data['coordinates'] = round_coords(data['coordinates'])
    env = geom.GetEnvelope()  # (minX, maxX, minY, maxY)
    return data, env


def sounding_points(geom):
    """Yield (lon, lat, depth_m) from a SOUNDG 3D MultiPoint geometry."""
    if geom is None:
        return
    name = geom.GetGeometryName()
    if name == 'POINT':
        if geom.GetZ() is not None:
            yield geom.GetX(), geom.GetY(), geom.GetZ()
    elif name in ('MULTIPOINT', 'GEOMETRYCOLLECTION'):
        for i in range(geom.GetGeometryCount()):
            yield from sounding_points(geom.GetGeometryRef(i))


def layer_fields(layer):
    """Field names a layer actually carries. S-57 attribute sets vary by
    cell -- e.g. some cells' BRIDGE layer has no OBJNAM -- so new-class
    reads go through get_field() instead of assuming the full schema."""
    defn = layer.GetLayerDefn()
    return {defn.GetFieldDefn(i).GetName()
            for i in range(defn.GetFieldCount())}


def get_field(feat, fields, name):
    return feat.GetField(name) if name in fields else None


def clean_name(value):
    """Chart object name without the '; MMSI: ...' style annotations the
    Michigan package appends to buoy names."""
    if not value:
        return None
    name = str(value).split(';')[0].strip()
    return name or None


def first_colour_name(value):
    codes = enc_store.parse_code_list(value)
    for code in codes:
        if code in enc_store.COLOURS:
            return enc_store.COLOURS[code]
    return None


def insert_row(conn, sql, row, idx_table, env):
    cur = conn.execute(sql, row)
    conn.execute(f'INSERT INTO {idx_table} VALUES (?,?,?,?,?)',
                 (cur.lastrowid, env[0], env[1], env[2], env[3]))
    return cur.lastrowid


def dist_m(lon1, lat1, lon2, lat2):
    dx = (lon2 - lon1) * 111320.0 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 110540.0
    return math.hypot(dx, dy)


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        BASE, 'data', 'enc', 'MI_ENCs', 'ENC_ROOT')
    files = sorted(glob.glob(os.path.join(root, '*', '*.000')))
    if not files:
        sys.exit(f'no .000 cells under {root}')
    db_tmp = os.path.join(BASE, 'data', 'enc', 'enc.db.tmp')
    db_out = os.path.join(BASE, 'data', 'enc', 'enc.db')
    if os.path.exists(db_tmp):
        os.unlink(db_tmp)
    conn = sqlite3.connect(db_tmp)
    conn.executescript(SCHEMA)
    totals = {'cells': 0, 'contours': 0, 'depth_areas': 0, 'soundings': 0,
              'seabed': 0, 'navaids': 0, 'bridges': 0, 'wrecks': 0,
              'routes': 0}
    for path in files:
        cell = os.path.basename(path)[:-4]
        band = int(cell[2]) if len(cell) > 2 and cell[2].isdigit() else 0
        ds = ogr.Open(path)
        if ds is None:
            print(f'WARN: cannot open {cell}', flush=True)
            continue
        extent = None
        covr = ds.GetLayerByName('M_COVR')
        if covr is not None and covr.GetFeatureCount():
            extent = covr.GetExtent()  # (minX, maxX, minY, maxY)
        if extent is None:
            dep = ds.GetLayerByName('DEPARE')
            extent = dep.GetExtent() if dep is not None else (0, 0, 0, 0)
        conn.execute('INSERT INTO cells VALUES (?,?,?,?,?,?)',
                     (cell, band, extent[0], extent[2], extent[1], extent[3]))
        totals['cells'] += 1

        layer = ds.GetLayerByName('DEPCNT')
        if layer is not None:
            for feat in layer:
                val = feat.GetField('VALDCO')
                if val is None:
                    continue
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                insert_row(conn,
                           'INSERT INTO contours (cell, band, depth_ft, geom) '
                           'VALUES (?,?,?,?)',
                           (cell, band, round(float(val) * FT, 1),
                            json.dumps(data)), 'idx_contours', env)
                totals['contours'] += 1

        layer = ds.GetLayerByName('DEPARE')
        if layer is not None:
            for feat in layer:
                d1, d2 = feat.GetField('DRVAL1'), feat.GetField('DRVAL2')
                if d1 is None or d2 is None:
                    continue
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                insert_row(conn,
                           'INSERT INTO depth_areas (cell, band, drval1_ft, '
                           'drval2_ft, geom) VALUES (?,?,?,?,?)',
                           (cell, band, round(float(d1) * FT, 1),
                            round(float(d2) * FT, 1), json.dumps(data)),
                           'idx_depth_areas', env)
                totals['depth_areas'] += 1

        layer = ds.GetLayerByName('SOUNDG')
        if layer is not None:
            for feat in layer:
                for lon, lat, zm in sounding_points(feat.GetGeometryRef()):
                    if zm is None:
                        continue
                    insert_row(conn,
                               'INSERT INTO soundings (cell, band, lon, lat, '
                               'depth_ft) VALUES (?,?,?,?,?)',
                               (cell, band, round(lon, 6), round(lat, 6),
                                round(float(zm) * FT, 1)),
                               'idx_soundings', (lon, lon, lat, lat))
                    totals['soundings'] += 1

        layer = ds.GetLayerByName('SBDARE')
        if layer is not None:
            fields = layer_fields(layer)
            for feat in layer:
                label = enc_store.natsur_label(
                    enc_store.parse_code_list(get_field(feat, fields, 'NATSUR')))
                if not label:
                    continue
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                insert_row(conn,
                           'INSERT INTO seabed (cell, band, label, geom) '
                           'VALUES (?,?,?,?)',
                           (cell, band, label, json.dumps(data)),
                           'idx_seabed', env)
                totals['seabed'] += 1

        # Aids to navigation: buoys + beacons first, then LIGHTS merged
        # onto a co-located aid in this cell (charts author them as
        # separate point features at the aid's position).
        aids = []  # dicts: kind, name, colour_name, light, lon, lat
        for layer_name, kind in AID_LAYERS:
            layer = ds.GetLayerByName(layer_name)
            if layer is None:
                continue
            fields = layer_fields(layer)
            for feat in layer:
                geom = feat.GetGeometryRef()
                if geom is None or geom.GetGeometryName() != 'POINT':
                    continue
                aids.append({
                    'kind': kind,
                    'name': clean_name(get_field(feat, fields, 'OBJNAM')),
                    'colour_name': first_colour_name(
                        get_field(feat, fields, 'COLOUR')),
                    'light': None,
                    'lon': round(geom.GetX(), 6),
                    'lat': round(geom.GetY(), 6)})
        layer = ds.GetLayerByName('LIGHTS')
        loose_lights = []
        if layer is not None:
            fields = layer_fields(layer)
            for feat in layer:
                geom = feat.GetGeometryRef()
                if geom is None or geom.GetGeometryName() != 'POINT':
                    continue
                characteristic = enc_store.light_characteristic(
                    get_field(feat, fields, 'LITCHR'),
                    enc_store.parse_code_list(get_field(feat, fields, 'COLOUR')),
                    get_field(feat, fields, 'SIGGRP'),
                    get_field(feat, fields, 'SIGPER'))
                lon, lat = round(geom.GetX(), 6), round(geom.GetY(), 6)
                best, best_d = None, LIGHT_MERGE_RADIUS_M
                for aid in aids:
                    if aid['light'] is not None:
                        continue
                    d = dist_m(lon, lat, aid['lon'], aid['lat'])
                    if d <= best_d:
                        best, best_d = aid, d
                if best is not None:
                    best['light'] = characteristic or None
                else:
                    loose_lights.append({
                        'kind': 'light',
                        'name': clean_name(get_field(feat, fields, 'OBJNAM')),
                        'colour_name': first_colour_name(
                            get_field(feat, fields, 'COLOUR')),
                        'light': characteristic or None,
                        'lon': lon, 'lat': lat})
        for aid in aids + loose_lights:
            insert_row(conn,
                       'INSERT INTO navaids (cell, band, kind, name, '
                       'colour_name, light, lon, lat) VALUES (?,?,?,?,?,?,?,?)',
                       (cell, band, aid['kind'], aid['name'],
                        aid['colour_name'], aid['light'], aid['lon'],
                        aid['lat']),
                       'idx_navaids', (aid['lon'], aid['lon'], aid['lat'],
                                       aid['lat']))
            totals['navaids'] += 1

        layer = ds.GetLayerByName('BRIDGE')
        if layer is not None:
            fields = layer_fields(layer)
            for feat in layer:
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                ver = get_field(feat, fields, 'VERCLR')
                hor = get_field(feat, fields, 'HORCLR')
                insert_row(conn,
                           'INSERT INTO bridges (cell, band, name, verclr_ft, '
                           'horclr_ft, clon, clat, geom) VALUES (?,?,?,?,?,?,?,?)',
                           (cell, band, clean_name(get_field(feat, fields, 'OBJNAM')),
                            round(float(ver) * FT, 1) if ver is not None else None,
                            round(float(hor) * FT, 1) if hor is not None else None,
                            round((env[0] + env[1]) / 2, 6),
                            round((env[2] + env[3]) / 2, 6),
                            json.dumps(data)), 'idx_bridges', env)
                totals['bridges'] += 1

        layer = ds.GetLayerByName('WRECKS')
        if layer is not None:
            fields = layer_fields(layer)
            for feat in layer:
                geom = feat.GetGeometryRef()
                if geom is None:
                    continue
                if geom.GetGeometryName() == 'POINT':
                    lon, lat = geom.GetX(), geom.GetY()
                else:  # area wreck (distributed remains): chart its centroid
                    centroid = geom.Centroid()
                    lon, lat = centroid.GetX(), centroid.GetY()
                catwrk = get_field(feat, fields, 'CATWRK')
                try:
                    catwrk = int(catwrk) if catwrk is not None else None
                except (TypeError, ValueError):
                    catwrk = None
                valsou = get_field(feat, fields, 'VALSOU')
                insert_row(conn,
                           'INSERT INTO wrecks (cell, band, catwrk, '
                           'catwrk_label, valsou_ft, lon, lat) '
                           'VALUES (?,?,?,?,?,?,?)',
                           (cell, band, catwrk,
                            enc_store.CATWRK.get(catwrk, 'wreck'),
                            round(float(valsou) * FT, 1)
                            if valsou is not None else None,
                            round(lon, 6), round(lat, 6)),
                           'idx_wrecks', (lon, lon, lat, lat))
                totals['wrecks'] += 1

        for layer_name, kind in ROUTE_LAYERS:
            layer = ds.GetLayerByName(layer_name)
            if layer is None:
                continue
            fields = layer_fields(layer)
            for feat in layer:
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                insert_row(conn,
                           'INSERT INTO routes (cell, band, kind, name, geom) '
                           'VALUES (?,?,?,?,?)',
                           (cell, band, kind,
                            clean_name(get_field(feat, fields, 'OBJNAM')),
                            json.dumps(data)), 'idx_routes', env)
                totals['routes'] += 1
        ds = None
        if totals['cells'] % 50 == 0:
            conn.commit()
            print(f"  ...{totals['cells']} cells", flush=True)
    conn.commit()
    conn.close()
    os.replace(db_tmp, db_out)
    print('DONE', totals, '->', db_out, flush=True)


if __name__ == '__main__':
    main()
