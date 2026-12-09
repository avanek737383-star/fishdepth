import os
import sqlite3
import tempfile
import unittest

import enc_store


class CodeListTests(unittest.TestCase):
    def test_gdal_list_of_strings(self):
        self.assertEqual(enc_store.parse_code_list(['4', '2']), [4, 2])

    def test_parenthesized_string(self):
        self.assertEqual(enc_store.parse_code_list('(4,2)'), [4, 2])

    def test_scalar_and_empty(self):
        self.assertEqual(enc_store.parse_code_list(4), [4])
        self.assertEqual(enc_store.parse_code_list('4'), [4])
        self.assertEqual(enc_store.parse_code_list(None), [])
        self.assertEqual(enc_store.parse_code_list(''), [])


class NatsurTests(unittest.TestCase):
    def test_single_and_multi(self):
        self.assertEqual(enc_store.natsur_label([4]), 'sand')
        self.assertEqual(enc_store.natsur_label([4, 2]), 'sand/clay')
        self.assertEqual(enc_store.natsur_label([9]), 'rock')

    def test_unknown_codes_skipped(self):
        self.assertEqual(enc_store.natsur_label([4, 99]), 'sand')
        self.assertEqual(enc_store.natsur_label([]), '')


class LightCharacteristicTests(unittest.TestCase):
    def test_flashing_with_group_colour_period(self):
        self.assertEqual(
            enc_store.light_characteristic(2, [4], '(2)', 6.0), 'Fl(2) G 6s')

    def test_single_flash_group_omitted(self):
        self.assertEqual(
            enc_store.light_characteristic(2, [3], '(1)', 2.5), 'Fl R 2.5s')

    def test_fixed_light_no_period(self):
        self.assertEqual(enc_store.light_characteristic(1, [1], None, None),
                         'F W')

    def test_morse_group_letter_kept(self):
        self.assertEqual(
            enc_store.light_characteristic(12, [1], '(A)', 12.0), 'Mo(A) W 12s')

    def test_unknown_rhythm_falls_back_to_colour_and_period(self):
        self.assertEqual(enc_store.light_characteristic(99, [4], None, 4.0),
                         'G 4s')

    def test_empty(self):
        self.assertEqual(enc_store.light_characteristic(None, [], None, None),
                         '')


class StoreQueryTests(unittest.TestCase):
    """Query helpers against a throwaway store built with the real schema."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        conn = sqlite3.connect(self.path)
        conn.executescript("""
        CREATE TABLE cells (name TEXT PRIMARY KEY, band INTEGER,
                            minlon REAL, minlat REAL, maxlon REAL, maxlat REAL);
        CREATE TABLE navaids (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                              kind TEXT, name TEXT, colour_name TEXT,
                              light TEXT, lon REAL, lat REAL);
        CREATE TABLE bridges (id INTEGER PRIMARY KEY, cell TEXT, band INTEGER,
                              name TEXT, verclr_ft REAL, horclr_ft REAL,
                              clon REAL, clat REAL, geom TEXT);
        CREATE VIRTUAL TABLE idx_navaids USING rtree(id, minlon, maxlon, minlat, maxlat);
        CREATE VIRTUAL TABLE idx_bridges USING rtree(id, minlon, maxlon, minlat, maxlat);
        INSERT INTO cells VALUES ('TEST5', 5, -85.0, 45.0, -84.0, 46.0);
        """)
        # The same buoy charted by two overlapping cells of one band.
        for cell in ('TEST5', 'TEST5B'):
            cur = conn.execute(
                'INSERT INTO navaids (cell, band, kind, name, colour_name, '
                'light, lon, lat) VALUES (?, 5, ?, ?, ?, ?, ?, ?)',
                (cell, 'buoy', 'Buoy 3', 'green', 'Fl G 4s', -84.6, 45.85))
            conn.execute('INSERT INTO idx_navaids VALUES (?,?,?,?,?)',
                         (cur.lastrowid, -84.6, -84.6, 45.85, 45.85))
        # Mackinac-style bridge: band-5 copy without clearances, band-4
        # copy with them. Merged query must surface the clearances.
        geom = '{"type":"Polygon","coordinates":[]}'
        for band, ver, hor in ((5, None, None), (4, 134.8, 3000.0)):
            cur = conn.execute(
                'INSERT INTO bridges (cell, band, name, verclr_ft, horclr_ft, '
                'clon, clat, geom) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                ('TEST5', band, 'Big Bridge', ver, hor, -84.6, 45.85, geom))
            conn.execute('INSERT INTO idx_bridges VALUES (?,?,?,?,?)',
                         (cur.lastrowid, -84.7, -84.5, 45.8, 45.9))
        conn.commit()
        conn.close()
        self._old_path, self._old_conn = enc_store.DB_PATH, enc_store._conn
        enc_store.DB_PATH, enc_store._conn = self.path, None

    def tearDown(self):
        if enc_store._conn is not None:
            enc_store._conn.close()
        enc_store.DB_PATH, enc_store._conn = self._old_path, self._old_conn
        os.unlink(self.path)

    def test_navaids_dedupe_across_cells(self):
        feats = enc_store.query_navaids('-84.8,45.7,-84.4,46.0', 5)
        self.assertEqual(len(feats), 1)
        self.assertEqual(feats[0]['properties']['LIGHT'], 'Fl G 4s')

    def test_bridges_merged_prefers_clearances(self):
        feats = enc_store.query_bridges('-84.8,45.7,-84.4,46.0', [5, 4])
        self.assertEqual(len(feats), 1)
        self.assertEqual(feats[0]['properties']['VERCLR_FT'], 134.8)
        self.assertEqual(feats[0]['properties']['HORCLR_FT'], 3000.0)


if __name__ == '__main__':
    unittest.main()
