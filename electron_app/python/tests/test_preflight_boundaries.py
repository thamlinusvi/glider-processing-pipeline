"""
USVI QC boundary per deployment: Stage 3 (pre_qaqc_config_check.py) saves a widened box in the
deployment's own config/qc/regional_boundaries.yml and never writes the shared one; Stage 4
(glider_qartod_qc.py) uses it in place of the shared box for that deployment only.
Run: py -3.10 -m unittest discover -s electron_app/python/tests -v
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(REPO, 'app'))
import pre_qaqc_config_check as pf  # noqa: E402

DEP = 'uvi_01-20230921T1324'
REAL_PATH = pf.BOUNDARIES_PATH
CURRENT = (-67.9, -64.5, 17.9, 19.3)        # lon_min, lon_max, lat_min, lat_max


class Base(unittest.TestCase):

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix='preflight_')      # data folder: has no qc/ in it
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.path = os.path.join(self.base, 'shared_boundaries.yml')
        self.config_dir = os.path.join(self.base, 'deployments', '2023', DEP, 'config', 'qc')
        self.own = os.path.join(self.config_dir, 'regional_boundaries.yml')
        shutil.copy(pf.BOUNDARIES_PATH, self.path)
        p = mock.patch.object(pf, 'BOUNDARIES_PATH', self.path)
        p.start()
        self.addCleanup(p.stop)

    def apply(self, rc):
        jf = os.path.join(self.base, 'in.json')
        with open(jf, 'w', encoding='utf-8') as f:
            json.dump({'configs': {'qctests.yml': {'action': 'create', 'content': 'x: 1\n'}},
                       'region_coverage': dict(rc, update_requested=True)}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pf.main(types.SimpleNamespace(base_dir=self.base, deployment=DEP, apply='', apply_file=jf))
        return code, out.getvalue()


class BoundaryTests(Base):

    def test_repo_path_is_the_real_file(self):
        self.assertEqual(os.path.normcase(REAL_PATH), os.path.normcase(os.path.join(
            REPO, 'qc', 'config', 'global_regional', 'regional_boundaries.yml')))
        self.assertTrue(os.path.isfile(REAL_PATH))

    def test_proposal_only_widens(self):
        self.assertEqual(pf.compute_proposed_boundary([17.39, 18.18], [-65.0507, -63.9537], CURRENT),
                         (16.9, 19.3, -67.9, -63.5))
        self.assertEqual(pf.compute_proposed_boundary([18.0, 18.5], [-66.0, -65.0], CURRENT),
                         (17.9, 19.3, -67.9, -64.5))

    def test_apply_saves_for_this_deployment_only(self):
        with open(self.path, encoding='utf-8') as f:
            shared = f.read()
        code, out = self.apply({'user_lat': [16.9, 19.3], 'user_lon': [-67.9, -63.5]})
        self.assertEqual(code, 0, out)
        data, path = pf.read_region_boundaries(self.config_dir)
        self.assertEqual(path, self.own)
        self.assertEqual([x['region'] for x in data['regions']], ['usvi'])
        self.assertEqual(pf.get_region_bounds(data), (-67.9, -63.5, 16.9, 19.3))
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(f.read(), shared)
        # another deployment still gets the shared box
        self.assertEqual(pf.read_region_boundaries(os.path.join(self.base, 'other'))[1], self.path)
        # and it can be widened again from its own file
        code, out = self.apply({'user_lat': [16.0, 19.3], 'user_lon': [-67.9, -63.5]})
        self.assertEqual(code, 0, out)
        self.assertEqual(pf.get_region_bounds(pf.read_region_boundaries(self.config_dir)[0]), (-67.9, -63.5, 16.0, 19.3))

    def test_bad_values_or_missing_shared_file_fail_without_writing(self):
        for rc in ({'user_lat': [None, 19.3], 'user_lon': [-67.9, -63.5]},
                   {'user_lat': [19.3, 16.9], 'user_lon': [-67.9, -63.5]}, {}):
            code, out = self.apply(rc)
            self.assertEqual(code, 1, out)
            self.assertIn('ERROR', out)
        os.remove(self.path)
        code, _ = self.apply({'user_lat': [16.9, 19.3], 'user_lon': [-67.9, -63.5]})
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.own))


def load_qc_module():
    """glider_qartod_qc.py with its Docker-only imports stubbed; region selection is all real."""
    def load_yaml(path):
        with open(path, encoding='utf-8') as f:
            return yaml.safe_load(f)

    class Config:
        def __init__(self, path):
            self.config = load_yaml(path)

    names = ['gsw', 'ioos_qc', 'ioos_qc.config', 'ioos_qc.streams', 'ioos_qc.results', 'ioos_qc.utils',
             'rugliderqc', 'rugliderqc.common', 'rugliderqc.loggers']
    stubs = {n: mock.MagicMock(name=n) for n in names}
    stubs['ioos_qc.config'].Config = Config
    stubs['ioos_qc.utils'].load_config_as_dict = load_yaml
    stubs['rugliderqc'].common = stubs['rugliderqc.common']
    stubs['rugliderqc.common'].convert_epoch_ts = lambda t: t
    spec = importlib.util.spec_from_file_location(
        'glider_qartod_qc_test', os.path.join(REPO, 'rugliderqc', 'scripts', 'glider_qartod_qc.py'))
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(mod)
    return mod


class Profile(dict):
    def __init__(self, lat, lon):
        super().__init__(profile_time=datetime.datetime(2023, 9, 25))
        self.profile_lat = types.SimpleNamespace(values=lat)
        self.profile_lon = types.SimpleNamespace(values=lon)


class QcRegionTests(Base):
    """Region Stage 4 picks for a profile, with and without the deployment's own boundary."""

    def test_deployment_boundary_is_used_by_qc(self):
        qc = load_qc_module()
        root = os.path.join(REPO, 'qc', 'config')
        region = lambda lat, lon, *a: qc.build_global_regional_config(Profile(lat, lon), root, *a)['region']
        self.assertEqual(region(18.3, -65.0), 'usvi')
        self.assertEqual(region(15.0, -62.0), 'global')
        self.assertEqual(region(15.0, -62.0, self.config_dir), 'global')     # no file of its own
        code, out = self.apply({'user_lat': [14.5, 19.3], 'user_lon': [-67.9, -61.5]})
        self.assertEqual(code, 0, out)
        self.assertEqual(region(15.0, -62.0, self.config_dir), 'usvi')       # this deployment
        self.assertEqual(region(15.0, -62.0, os.path.join(self.base, 'other')), 'global')
        self.assertEqual(region(40.0, -72.0, self.config_dir), region(40.0, -72.0))   # other regions kept


if __name__ == '__main__':
    unittest.main()
