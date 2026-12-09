#!/usr/bin/env python3
"""Ingest NOAA ENC (S-57) cells into FishDepth's local store (enc_store.py).

Source: NOAA Michigan ENC package (MI_ENCs.zip from charts.noaa.gov,
public domain US federal work), extracted under data/enc/MI_ENCs/.
Extracts, per cell: DEPCNT (VALDCO), DEPARE (DRVAL1/DRVAL2) and SOUNDG
point depths. ENC stores metres; everything is converted to FEET here.
Geometries are rounded to 6 dp. Builds data/enc/enc.db atomically
(writes enc.db.tmp, renames on success).

Usage: python3 ingest_enc.py [enc_root]   (default data/enc/MI_ENCs/ENC_ROOT)
"""
import glob
import json
import os
import sqlite3
import sys

from osgeo import ogr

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
CREATE VIRTUAL TABLE idx_contours USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_depth_areas USING rtree(id, minlon, maxlon, minlat, maxlat);
CREATE VIRTUAL TABLE idx_soundings USING rtree(id, minlon, maxlon, minlat, maxlat);
"""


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
    totals = {'cells': 0, 'contours': 0, 'depth_areas': 0, 'soundings': 0}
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
            rows, idx = [], []
            for feat in layer:
                val = feat.GetField('VALDCO')
                if val is None:
                    continue
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                rows.append((cell, band, round(float(val) * FT, 1),
                             json.dumps(data)))
                idx.append(env)
            for i, (row, env) in enumerate(zip(rows, idx)):
                cur = conn.execute(
                    'INSERT INTO contours (cell, band, depth_ft, geom) '
                    'VALUES (?,?,?,?)', row)
                conn.execute('INSERT INTO idx_contours VALUES (?,?,?,?,?)',
                             (cur.lastrowid, env[0], env[1], env[2], env[3]))
            totals['contours'] += len(rows)

        layer = ds.GetLayerByName('DEPARE')
        if layer is not None:
            rows, idx = [], []
            for feat in layer:
                d1, d2 = feat.GetField('DRVAL1'), feat.GetField('DRVAL2')
                if d1 is None or d2 is None:
                    continue
                data, env = geom_geojson(feat.GetGeometryRef())
                if data is None:
                    continue
                rows.append((cell, band, round(float(d1) * FT, 1),
                             round(float(d2) * FT, 1), json.dumps(data)))
                idx.append(env)
            for row, env in zip(rows, idx):
                cur = conn.execute(
                    'INSERT INTO depth_areas (cell, band, drval1_ft, drval2_ft, geom) '
                    'VALUES (?,?,?,?,?)', row)
                conn.execute('INSERT INTO idx_depth_areas VALUES (?,?,?,?,?)',
                             (cur.lastrowid, env[0], env[1], env[2], env[3]))
            totals['depth_areas'] += len(rows)

        layer = ds.GetLayerByName('SOUNDG')
        if layer is not None:
            pts = []
            for feat in layer:
                for lon, lat, zm in sounding_points(feat.GetGeometryRef()):
                    if zm is None:
                        continue
                    pts.append((cell, band, round(lon, 6), round(lat, 6),
                                round(float(zm) * FT, 1)))
            for row in pts:
                cur = conn.execute(
                    'INSERT INTO soundings (cell, band, lon, lat, depth_ft) '
                    'VALUES (?,?,?,?,?)', row)
                conn.execute('INSERT INTO idx_soundings VALUES (?,?,?,?,?)',
                             (cur.lastrowid, row[2], row[2], row[3], row[3]))
            totals['soundings'] += len(pts)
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
