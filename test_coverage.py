import unittest
from unittest.mock import patch
from shapely.geometry import box, mapping, LineString
import bathymetry as b

class FocusCoverageTests(unittest.TestCase):
    def test_gap_visible_despite_neighboring_contours(self):
        lakes=[(box(0,0,10,10),{'TYPE':'lake','NAME':'Muskegon Lake','OBJECTID':35594})]
        with patch.object(b,'inland_boundaries',return_value=lakes), \
             patch.object(b,'_survey_sheet_at',return_value=None):
            gap=b.focused_lake_coverage('2,2,8,8',[{'properties':{'water':'Lake Michigan','waterbody_id':None}}],True)
        self.assertEqual(gap['status'],'coverage_gap')
        self.assertIn('Muskegon Lake',gap['message'])
    def test_own_contours_clear_gap(self):
        with patch.object(b,'inland_boundaries',return_value=[(box(0,0,10,10),{'TYPE':'lake','NAME':'Muskegon Lake','OBJECTID':35594})]):
            result=b.focused_lake_coverage('2,2,8,8',[{'properties':{'waterbody_id':35594}}],True)
        self.assertEqual(result['status'],'surveyed_in_view')
        self.assertEqual(result['message'],'')
    def test_off_lake_no_named_gap(self):
        with patch.object(b,'inland_boundaries',return_value=[(box(0,0,1,1),{'TYPE':'lake','NAME':'Other'})]):
            self.assertIsNone(b.focused_lake_coverage('2,2,8,8',[],True))
    def test_provider_failure_is_not_coverage_gap(self):
        self.assertIsNone(b.focused_lake_coverage('2,2,8,8',[],False))
        with patch.object(b,'inland_boundaries',side_effect=RuntimeError('offline')):
            self.assertEqual(b.focused_lake_coverage('2,2,8,8',[],True)['status'],'unknown')

    def test_enc_contours_inside_lake_clear_gap(self):
        # Regression (Dec 14 2026): NOAA ENC lines carry no state
        # waterbody_id; Muskegon Lake bannered a gap over its own chart.
        lakes=[(box(0,0,10,10),{'TYPE':'lake','NAME':'Muskegon Lake','OBJECTID':35594})]
        enc={'properties':{'water':'NOAA ENC US5MKGFE','DEPTH_FT':11.8},
             'geometry':mapping(LineString([(2,5),(8,5)]))}
        with patch.object(b,'inland_boundaries',return_value=lakes):
            result=b.focused_lake_coverage('2,2,8,8',[enc],True)
        self.assertEqual(result['status'],'surveyed_in_view')
    def test_neighbor_line_touching_shore_still_gap(self):
        lakes=[(box(0,0,10,10),{'TYPE':'lake','NAME':'Gap Lake','OBJECTID':1})]
        touch={'properties':{'DEPTH_FT':10},
               'geometry':mapping(LineString([(-5,5),(0.0001,5)]))}
        with patch.object(b,'inland_boundaries',return_value=lakes), \
             patch.object(b,'_survey_sheet_at',return_value=None):
            result=b.focused_lake_coverage('2,2,8,8',[touch],True)
        self.assertEqual(result['status'],'coverage_gap')
    def test_zero_depth_shoreline_does_not_clear_gap(self):
        lakes=[(box(0,0,10,10),{'TYPE':'lake','NAME':'Crooked Lake','OBJECTID':48673})]
        shore={'properties':{'DEPTH_FT':0,'waterbody_id':48673},
               'geometry':mapping(LineString([(2,5),(8,5)]))}
        with patch.object(b,'inland_boundaries',return_value=lakes), \
             patch.object(b,'_survey_sheet_at',return_value={'lake':'Upper Crooked Lake'}):
            result=b.focused_lake_coverage('2,2,8,8',[shore],True)
        self.assertEqual(result['status'],'survey_sheet')

if __name__=='__main__':unittest.main()
