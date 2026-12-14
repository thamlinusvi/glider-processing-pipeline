"""Tests for Generate Config and the Settings → Config Template endpoints.

Runs entirely on a temporary copy: REPO_DIR is redirected to a throw-away folder that
holds the repo's raw_json/ templates plus small synthetic uvi_01 / uvi_02 configs, so
real deployment configs are never read or written. No network access.

    py -3.10 -m unittest discover -s electron_app/python/tests -v
"""
import importlib.util
import json
import os
import shutil
import ssl
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
REAL_RAW_JSON = os.path.join(REPO, 'glider_config_files_json', 'raw_json')

server = None


def setUpModule():
    global server
    argv = sys.argv
    sys.argv = ['server.py', tempfile.gettempdir(), '5999']   # server.py reads BASE_DIR/PORT at import
    try:
        spec = importlib.util.spec_from_file_location(
            'glider_server_under_test', os.path.join(REPO, 'electron_app', 'python', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
    finally:
        sys.argv = argv


# Synthetic configs. Values are deliberately distinct per glider so a leak is detectable.
GLIDERS = {
    'uvi_01': {'serial': '1108', 'wmo': '8901044', 'optode': '1082'},
    'uvi_02': {'serial': '1107', 'wmo': '8901045', 'optode': '1025'},
}
NON_STANDARD_GA = {   # what an old config might carry that the template must override
    'creator_name': 'Rutgers Center for Ocean Observing Leadership Glider Data Team',
    'creator_type': 'group',
    'infoUrl': 'https://rucool.marine.rutgers.edu',
    'naming_authority': 'edu.rutgers.rucool',
    'title': ' ',
}


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=4)


def _read(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


class GenerateConfigTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='gencfg_test_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # REPO_DIR → <tmp>/repo, so anything escaping it lands in <tmp> where we can see it
        self.repo = os.path.join(self.tmp, 'repo')
        self.cfg = os.path.join(self.repo, 'glider_config_files_json')
        shutil.copytree(REAL_RAW_JSON, os.path.join(self.cfg, 'raw_json'))
        self._old_repo_dir = server.REPO_DIR
        server.REPO_DIR = self.repo
        self.addCleanup(setattr, server, 'REPO_DIR', self._old_repo_dir)
        self.client = server.app.test_client()
        self.template = _read(os.path.join(self.cfg, 'raw_json', 'uvi_config_template.json'))
        for glider, info in GLIDERS.items():
            self._make_config(f'{glider}-20250101T0000', info)

    # ── helpers ─────────────────────────────────────────────────────────────────
    def _make_config(self, dep, info, mission=None):
        glider = dep.split('-')[0]
        mission = mission or {'summary': f'{dep} summary', 'comment': f'{dep} comment',
                              'project': 'PAM', 'sea_name': 'Caribbean Sea'}
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            d = os.path.join(self.cfg, glider, dep, sub)
            _write(os.path.join(d, 'global_attributes.json'),
                   dict(NON_STANDARD_GA, id=dep, **mission))
            _write(os.path.join(d, 'deployment.json'), {
                'glider': glider, 'trajectory_name': dep,
                'global_attributes': dict(mission, deployment=dep, wmo_id=info['wmo'],
                                          wmo_platform_code=info['wmo'], gts_ingest='True'),
                'platform': {'id': glider, 'serial_number': info['serial'], 'wmo_id': info['wmo'],
                             'long_name': f'{glider} Slocum G3S', 'glider_type': 'Slocum G3s',
                             'instruments': 'instrument_optode'},
            })
            _write(os.path.join(d, 'instruments.json'), [
                {'nc_var_name': 'instrument_optode', 'type': 'i4',
                 'attrs': {'serial_number': info['optode']}}])
            _write(os.path.join(d, 'sensor_defs.json'), {'marker': f'{dep}/{sub}'})

    def _generate(self, dep, **payload):
        return self.client.post(f'/api/deployment/{dep}/metadata/generate', json=payload)

    def _files(self, dep, sub='science_profile'):
        d = os.path.join(self.cfg, dep.split('-')[0], dep, sub)
        return (_read(os.path.join(d, 'global_attributes.json')),
                _read(os.path.join(d, 'deployment.json')))

    def assertStandardFields(self, ga, dep_json, sub='science_profile'):
        """Every template value is present, except cdm_* overrides on trajectory folders."""
        for k, v in self.template['global_attributes'].items():
            if sub != 'science_profile' and k == 'cdm_profile_variables':
                continue
            self.assertEqual(ga.get(k), v, f'global_attributes.{k}')
        for k, v in self.template['deployment_global_attributes'].items():
            self.assertEqual(dep_json['global_attributes'].get(k), v, f'deployment GA.{k}')


class TestTemplateStandardFields(GenerateConfigTestCase):

    def test_template_file_is_valid(self):
        self.assertIsNone(server._validate_config_template(self.template))
        ga = self.template['global_attributes']
        self.assertEqual(ga['creator_name'], 'Travis Hamlin')
        self.assertIn('uvi.edu', ga['infoUrl'])
        self.assertIn('rucool.marine.rutgers.edu', ga['references'])
        self.assertIn('Manual-for-QC-of-Glider-Data', ga['references'])
        for k in ('cdm_data_type', 'featureType', 'title'):   # set automatically, not template fields
            self.assertNotIn(k, ga)
        self.assertNotIn('references', self.template['deployment_global_attributes'])

    def test_references_written_once_with_both_urls(self):
        """The deployment.json block overrides global_attributes.json in gncutils, so
        references must only be in global_attributes.json or its value is lost."""
        dep = 'uvi_02-20990101T0000'
        self._generate(dep, copy_from='uvi_02-20250101T0000')
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            ga, dj = self._files(dep, sub)
            self.assertEqual(ga['references'], self.template['global_attributes']['references'])
            self.assertNotIn('references', dj['global_attributes'])

    def test_both_gliders_get_the_same_standard_fields(self):
        for glider in GLIDERS:
            dep = f'{glider}-20990101T0000'
            r = self._generate(dep, copy_from=f'{glider}-20250101T0000', summary='new mission')
            self.assertEqual(r.status_code, 200, r.get_json())
            for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
                ga, dj = self._files(dep, sub)
                self.assertStandardFields(ga, dj, sub)
                self.assertEqual(ga['summary'], 'new mission')
                self.assertEqual(ga['id'], dep)

    def test_old_config_values_do_not_leak(self):
        dep = 'uvi_02-20990101T0000'
        self._generate(dep, copy_from='uvi_02-20250101T0000')
        ga, _ = self._files(dep)
        for k, old in NON_STANDARD_GA.items():
            self.assertNotEqual(ga.get(k), old, f'{k} came from the old config, not the template')

    def test_cdm_attributes_per_folder(self):
        dep = 'uvi_02-20990101T0000'
        self._generate(dep, copy_from='uvi_02-20250101T0000')
        # Values match what gncutils + Stage 6 put in the NetCDF files (checked on beluga)
        ga, dj = self._files(dep, 'science_profile')
        self.assertEqual(ga['cdm_data_type'], 'TrajectoryProfile')
        self.assertEqual(ga['featureType'], 'TrajectoryProfile')
        self.assertEqual(dj['global_attributes']['cdm_data_type'], 'TrajectoryProfile')
        self.assertEqual(ga['cdm_profile_variables'], 'profile_id')
        self.assertEqual(ga['title'], '')
        for sub in ('science_trajectory', 'trajectory_flight'):
            ga, dj = self._files(dep, sub)
            self.assertEqual(ga['cdm_data_type'], 'Trajectory')
            self.assertEqual(ga['featureType'], 'trajectory')
            self.assertNotIn('cdm_profile_variables', ga)
            self.assertEqual(dj['global_attributes']['cdm_data_type'], 'Trajectory')
            self.assertNotIn('cdm_profile_variables', dj['global_attributes'])

    def test_computed_fields_written_blank(self):
        dep = 'uvi_02-20990101T0000'
        self._generate(dep, copy_from='uvi_02-20250101T0000')
        ga, _ = self._files(dep)
        for k in server._COMPUTED_GA_KEYS:
            self.assertEqual(ga[k], '', k)

    def test_missing_template_blocks_generation(self):
        os.remove(os.path.join(self.cfg, 'raw_json', 'uvi_config_template.json'))
        r = self._generate('uvi_02-20990101T0000', copy_from='uvi_02-20250101T0000')
        self.assertEqual(r.status_code, 409)
        self.assertFalse(os.path.exists(os.path.join(self.cfg, 'uvi_02', 'uvi_02-20990101T0000')))


class TestPlatformAndCopyFrom(GenerateConfigTestCase):

    def test_cross_glider_copy_from_keeps_own_identity(self):
        """Bug: copying from a uvi_01 deployment used to write uvi_01's serial/WMO into uvi_02."""
        dep = 'uvi_02-20990101T0000'
        r = self._generate(dep, copy_from='uvi_01-20250101T0000')
        self.assertEqual(r.status_code, 200, r.get_json())
        _, dj = self._files(dep)
        self.assertEqual(dj['platform']['serial_number'], '1107')
        self.assertEqual(dj['platform']['id'], 'uvi_02')
        self.assertEqual(dj['global_attributes']['wmo_id'], '8901045')
        self.assertEqual(dj['glider'], 'uvi_02')
        # sensor defs / instruments still copied from the chosen deployment, with a warning
        sd = _read(os.path.join(self.cfg, 'uvi_02', dep, 'science_profile', 'sensor_defs.json'))
        self.assertEqual(sd['marker'], 'uvi_01-20250101T0000/science_profile')
        self.assertTrue(any('different glider' in w for w in r.get_json()['warnings']))

    def test_erddap_platform_and_instruments(self):
        dep = 'uvi_02-20990101T0000'
        instruments = [{'nc_var_name': 'instrument_rbrctd', 'type': 'i4',
                        'attrs': {'serial_number': '212390', 'calibration_date': '2025-12-01'}},
                       {'nc_var_name': 'instrument_optode', 'type': 'i4',
                        'attrs': {'serial_number': '1025'}}]
        r = self._generate(dep, copy_from='uvi_02-20250101T0000', instruments=instruments,
                           platform={'id': 'uvi_02', 'serial_number': '1107', 'os_version': '11.04',
                                     'instruments': 'instrument_rbrctd'},
                           erddap_global={'wmo_id': '8901045', 'gts_ingest': 'True'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()['platform_source'], 'ERDDAP')
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            _, dj = self._files(dep, sub)
            self.assertEqual(dj['platform']['os_version'], '11.04')
            self.assertEqual(dj['platform']['glider_type'], 'Slocum G3s')   # kept from same glider
            self.assertEqual(dj['platform']['instruments'], 'instrument_rbrctd,instrument_optode')
            inst = _read(os.path.join(self.cfg, 'uvi_02', dep, sub, 'instruments.json'))
            self.assertEqual(inst, instruments)

    def test_no_platform_source_is_an_error(self):
        r = self._generate('uvi_03-20990101T0000')
        self.assertEqual(r.status_code, 400)
        self.assertIn('ERDDAP', r.get_json()['error'])

    def test_new_glider_with_erddap_platform(self):
        dep = 'uvi_03-20990101T0000'
        r = self._generate(dep, platform={'id': 'uvi_03', 'serial_number': '9999', 'wmo_id': '123'})
        self.assertEqual(r.status_code, 200, r.get_json())
        ga, dj = self._files(dep)
        self.assertStandardFields(ga, dj)
        self.assertEqual(dj['global_attributes']['wmo_id'], '123')

    def test_missing_files_warning(self):
        r = self._generate('uvi_02-20990101T0000')   # no copy_from, no ERDDAP instruments
        self.assertEqual(r.status_code, 200, r.get_json())
        warnings = ' '.join(r.get_json()['warnings'])
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            self.assertIn(f'{sub}/ has no sensor_defs.json or instruments.json', warnings)


class TestRegenerateExisting(GenerateConfigTestCase):

    def test_blank_form_keeps_existing_mission_fields(self):
        dep = 'uvi_02-20250101T0000'
        r = self._generate(dep, comment='updated comment')
        self.assertEqual(r.status_code, 200, r.get_json())
        ga, dj = self._files(dep)
        self.assertEqual(ga['summary'], f'{dep} summary')          # kept
        self.assertEqual(ga['comment'], 'updated comment')         # replaced
        self.assertEqual(dj['global_attributes']['summary'], f'{dep} summary')
        self.assertEqual(r.get_json()['platform_source'], dep)     # its own platform block
        self.assertStandardFields(ga, dj)

    def test_regenerate_keeps_folder_instruments_in_platform(self):
        dep = 'uvi_02-20250101T0000'
        self._generate(dep)
        _, dj = self._files(dep)
        self.assertEqual(dj['platform']['instruments'], 'instrument_optode')

    def test_blank_placeholders_always_written(self):
        # old-style config: placeholders present as ' ', glider_type blank
        dep = 'uvi_01-20250101T0000'
        p = os.path.join(self.cfg, 'uvi_01', dep, 'science_profile', 'deployment.json')
        d = _read(p)
        d['trajectory_datetime'] = ' '
        d['global_attributes']['deployment_name'] = ' '
        d['platform'].update(glider_type=' ', instrument=' ', comment=' ')
        _write(p, d)
        self.assertEqual(self._generate(dep).status_code, 200)
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            _, dj = self._files(dep, sub)
            self.assertEqual(dj['trajectory_datetime'], '', sub)
            self.assertEqual(dj['trajectory_name'], dep, sub)    # what gncutils actually uses
            self.assertEqual(dj['global_attributes']['deployment_name'], '', sub)
            for k in ('instrument', 'comment'):
                self.assertEqual(dj['platform'][k], '', f'{sub} platform.{k}')
            self.assertEqual(dj['platform']['glider_type'], 'Slocum G3s', sub)   # from the template
        # a new deployment with only an ERDDAP platform still gets the placeholders
        r = self._generate('uvi_02-20990101T0000', platform={'id': 'uvi_02', 'serial_number': '1107'})
        self.assertEqual(r.status_code, 200, r.get_json())
        _, dj = self._files('uvi_02-20990101T0000')
        self.assertEqual(dj['platform']['glider_type'], 'Slocum G3s')
        self.assertEqual((dj['platform']['instrument'], dj['platform']['comment']), ('', ''))
        self.assertEqual(dj['global_attributes']['deployment_name'], '')
        self.assertEqual(dj['trajectory_datetime'], '')

    def test_template_platform_glider_type(self):
        self.assertEqual(self.template['platform_attributes'], {'glider_type': 'Slocum G3s'})
        dep = 'uvi_01-20250101T0000'
        p = os.path.join(self.cfg, 'uvi_01', dep, 'science_profile', 'deployment.json')
        d = _read(p)
        d['platform']['glider_type'] = 'old value'
        _write(p, d)
        # template wins over the old config and over ERDDAP
        r = self._generate(dep, platform={'id': 'uvi_01', 'serial_number': '1108', 'glider_type': 'x'})
        self.assertEqual(r.status_code, 200, r.get_json())
        for sub in ('science_profile', 'science_trajectory', 'trajectory_flight'):
            self.assertEqual(self._files(dep, sub)[1]['platform']['glider_type'], 'Slocum G3s', sub)
        # a template change reaches the next Generate
        tmpl = dict(self.template, platform_attributes={'glider_type': 'Slocum G3', 'maker': ''})
        self.assertEqual(self.client.post('/api/settings/config-template',
                                          json={'template': tmpl}).status_code, 200)
        self._generate(dep)
        plat = self._files(dep)[1]['platform']
        self.assertEqual(plat['glider_type'], 'Slocum G3')
        self.assertIn('maker', plat)                       # blank template value = placeholder

    def test_template_platform_rejects_identity_keys(self):
        for k in ('serial_number', 'wmo_id', 'id', 'instruments'):
            tmpl = dict(self.template, platform_attributes={k: 'x'})
            r = self.client.post('/api/settings/config-template', json={'template': tmpl})
            self.assertEqual(r.status_code, 400, k)
            self.assertIn(k, r.get_json()['error'])
        # older template files without the section still load
        old = {k: v for k, v in self.template.items() if k != 'platform_attributes'}
        self.assertIsNone(server._validate_config_template(old))
        r = self.client.get('/api/settings/config-template/from/uvi_02-20250101T0000')
        self.assertEqual(r.get_json()['template']['platform_attributes'], {'glider_type': 'Slocum G3s'})

    def test_hand_filled_placeholders_survive_regenerate(self):
        dep = 'uvi_02-20250101T0000'
        p = os.path.join(self.cfg, 'uvi_02', dep, 'science_profile', 'deployment.json')
        d = _read(p)
        d['global_attributes']['deployment_name'] = 'Mission 6'
        d['platform']['comment'] = 'hand note'
        _write(p, d)
        # ERDDAP platform replaces the block but must not wipe hand-filled values
        r = self._generate(dep, platform={'id': 'uvi_02', 'serial_number': '1107', 'comment': ''})
        self.assertEqual(r.status_code, 200, r.get_json())
        _, dj = self._files(dep, 'science_trajectory')
        self.assertEqual(dj['global_attributes']['deployment_name'], 'Mission 6')
        self.assertEqual(dj['platform']['comment'], 'hand note')
        self.assertEqual(dj['platform']['glider_type'], 'Slocum G3s')
        # deployment_name is per-deployment: never copied into a different deployment
        self._generate('uvi_02-20990101T0000', platform={'id': 'uvi_02', 'serial_number': '1107'})
        _, dj = self._files('uvi_02-20990101T0000')
        self.assertEqual(dj['global_attributes']['deployment_name'], '')

    def test_generate_defaults_endpoint(self):
        r = self.client.get('/api/deployment/uvi_02-20250101T0000/metadata/generate-defaults')
        self.assertEqual(r.get_json()['fields']['summary'], 'uvi_02-20250101T0000 summary')
        r = self.client.get('/api/deployment/uvi_02-20990101T0000/metadata/generate-defaults')
        self.assertEqual(r.get_json()['fields'], {})


class TestInputValidation(GenerateConfigTestCase):

    def test_bad_deployment_name_rejected_and_nothing_written(self):
        before = set(os.listdir(self.tmp))
        r = self._generate('..', subdirs=['science_profile'])
        self.assertIn(r.status_code, (400, 404))
        self.assertEqual(set(os.listdir(self.tmp)), before)
        self.assertEqual(self._generate('not_a_deployment').status_code, 400)

    def test_bad_copy_from_rejected(self):
        for bad in ('../../etc', 'uvi_02-20990101T0000'):   # traversal, and copying from itself
            r = self._generate('uvi_02-20990101T0000', copy_from=bad)
            self.assertEqual(r.status_code, 400, bad)


class TestTemplateEndpoints(GenerateConfigTestCase):

    def test_get(self):
        j = self.client.get('/api/settings/config-template').get_json()
        self.assertIsNone(j['error'])
        self.assertEqual(j['template'], self.template)

    def test_save_rejects_per_deployment_fields(self):
        for section, key in (('global_attributes', 'summary'), ('global_attributes', 'id'),
                             ('global_attributes', 'time_coverage_start'),
                             ('global_attributes', 'cdm_data_type'), ('global_attributes', 'featureType'),
                             ('global_attributes', 'title'),
                             ('deployment_global_attributes', 'wmo_id'),
                             ('deployment_global_attributes', 'cdm_data_type'),
                             ('deployment_global_attributes', 'references')):
            bad = json.loads(json.dumps(self.template))
            bad[section][key] = 'x'
            r = self.client.post('/api/settings/config-template', json={'template': bad})
            self.assertEqual(r.status_code, 400, key)
        r = self.client.post('/api/settings/config-template', json={'template': {'global_attributes': []}})
        self.assertEqual(r.status_code, 400)

    def test_save_roundtrip_changes_generated_configs(self):
        new = json.loads(json.dumps(self.template))
        new['global_attributes']['creator_email'] = 'someone@example.org'
        r = self.client.post('/api/settings/config-template', json={'template': new})
        self.assertEqual(r.status_code, 200, r.get_json())
        dep = 'uvi_01-20990101T0000'
        self._generate(dep, copy_from='uvi_01-20250101T0000')
        ga, _ = self._files(dep)
        self.assertEqual(ga['creator_email'], 'someone@example.org')

    def test_from_deployment_strips_per_deployment_fields(self):
        j = self.client.get('/api/settings/config-template/from/uvi_02-20250101T0000').get_json()
        t = j['template']
        self.assertIsNone(server._validate_config_template(t))
        self.assertNotIn('summary', t['global_attributes'])
        self.assertNotIn('id', t['global_attributes'])
        self.assertNotIn('wmo_id', t['deployment_global_attributes'])
        self.assertEqual(self.client.get('/api/settings/config-template/from/..').status_code, 400)

    def test_from_deployment_uses_effective_references(self):
        """references in the deployment.json block is what reaches the files, so it wins."""
        p = os.path.join(self.cfg, 'uvi_02', 'uvi_02-20250101T0000', 'science_profile')
        ga = _read(os.path.join(p, 'global_attributes.json'))
        dj = _read(os.path.join(p, 'deployment.json'))
        ga['references'] = 'https://dead.example'
        dj['global_attributes']['references'] = 'https://live.example'
        _write(os.path.join(p, 'global_attributes.json'), ga)
        _write(os.path.join(p, 'deployment.json'), dj)
        t = self.client.get('/api/settings/config-template/from/uvi_02-20250101T0000').get_json()['template']
        self.assertEqual(t['global_attributes']['references'], 'https://live.example')
        self.assertNotIn('references', t['deployment_global_attributes'])
        self.assertIsNone(server._validate_config_template(t))


class TestTemplateFilesViewer(GenerateConfigTestCase):

    def test_list_marks_used_files(self):
        files = {f['name']: f for f in self.client.get('/api/settings/template-files').get_json()['files']}
        self.assertIn('uvi_config_template.json', files)
        self.assertTrue(files['uvi_config_template.json']['role'])
        self.assertTrue(files['sci-sensor_defs.json']['role'])
        self.assertIsNone(files['global_attributes.json']['role'])   # no longer read by the app

    def test_read_and_save(self):
        r = self.client.get('/api/settings/template-files/instruments_template.json')
        self.assertEqual(r.status_code, 200)
        content = r.get_json()['content']
        text = json.dumps(content, indent=2)
        r = self.client.post('/api/settings/template-files/instruments_template.json', json={'content': text})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(_read(os.path.join(self.cfg, 'raw_json', 'instruments_template.json')), content)

    def test_save_rejects_bad_json_and_bad_template(self):
        r = self.client.post('/api/settings/template-files/instruments_template.json', json={'content': '{oops'})
        self.assertEqual(r.status_code, 400)
        bad = json.loads(json.dumps(self.template))
        bad['global_attributes']['summary'] = 'per-mission'
        r = self.client.post('/api/settings/template-files/uvi_config_template.json',
                             json={'content': json.dumps(bad)})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(_read(os.path.join(self.cfg, 'raw_json', 'uvi_config_template.json')), self.template)

    def test_only_existing_raw_json_files(self):
        # A traversal attempt never reaches the route (Flask answers 405/404 itself);
        # either way nothing outside raw_json/ may be served or written.
        for name in ('..%2F..%2Fserver.py', '..', 'new_file.json', 'x.txt'):
            self.assertIn(self.client.get(f'/api/settings/template-files/{name}').status_code, (404, 405), name)
            r = self.client.post(f'/api/settings/template-files/{name}', json={'content': '{}'})
            self.assertIn(r.status_code, (404, 405), name)
        self.assertFalse(os.path.exists(os.path.join(self.cfg, 'raw_json', 'new_file.json')))

    def test_invalid_file_returns_raw_text(self):
        with open(os.path.join(self.cfg, 'raw_json', 'instruments_template.json'), 'w') as f:
            f.write('{"broken": ')
        j = self.client.get('/api/settings/template-files/instruments_template.json').get_json()
        self.assertIn('Invalid JSON', j['error'])
        self.assertEqual(j['raw'], '{"broken": ')


class TestErddapHelpers(unittest.TestCase):

    def test_normalize_url(self):
        n = server._normalize_erddap_url
        base = 'https://slocum-data.marine.rutgers.edu/erddap'
        want = f'{base}/info/uvi_02-20250306T1911-profile-sci-rt/index.json'
        self.assertEqual(n(f'{base}/tabledap/uvi_02-20250306T1911-profile-sci-rt.html'), want)
        self.assertEqual(n(f'{base}/info/uvi_02-20250306T1911-profile-sci-rt/index.html'), want)

    def test_parse_instruments_and_platform(self):
        rows = [
            ['variable', 'instrument_rbrctd', '', 'int', ''],
            ['attribute', 'instrument_rbrctd', 'serial_number', 'String', '212386'],
            ['attribute', 'instrument_rbrctd', 'actual_range', 'int', '0, 0'],      # skipped
            ['attribute', 'platform', 'serial_number', 'String', '1107'],
            ['attribute', 'platform', 'depth_rating', 'String', '1000m'],
            ['attribute', 'platform', 'ioos_category', 'String', 'Identifier'],     # skipped
            ['attribute', 'NC_GLOBAL', 'title', 'String', 'x'],
        ]
        inst = server._erddap_instruments(rows)
        self.assertEqual(inst, [{'nc_var_name': 'instrument_rbrctd', 'type': 'i4',
                                 'attrs': {'serial_number': '212386'}}])
        self.assertEqual(server._erddap_platform(rows),
                         {'serial_number': '1107', 'depth_rating': '1000m'})

    def test_ssl_context_adds_certifi(self):
        try:
            import certifi  # noqa: F401
        except ImportError:
            self.skipTest('certifi not installed')
        plain = ssl.create_default_context().cert_store_stats()['x509_ca']
        ctx = server._ssl_ctx()
        self.assertIsNotNone(ctx)
        self.assertGreater(ctx.cert_store_stats()['x509_ca'], plain)


if __name__ == '__main__':
    unittest.main()
