"""Tests for Stage 1c — Select Mission Data (app/pipeline/mission_select.py + its endpoints).

Everything runs on synthetic DAT files in a temporary folder; the patterns mirror what was
found in real deployments (bench tests before launch, earlier missions still in the folder,
repeated od5.mi restarts at launch, a second od.mi marking the next mission, a later bench
test months after recovery).

    py -3.10 -m unittest discover -s electron_app/python/tests -v
"""
import datetime
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'app'))

from pipeline import mission_select as ms   # noqa: E402

SUB = ms.SUBDIR


def dat_name(glider, t, mission_no, seg_no):
    """Slocum-style DAT name: <glider>_<year>_<0-based day>_<mission>_<segment>_dbd.dat"""
    day = (t - datetime.datetime(t.year, 1, 1)).days
    return f'{glider}_{t.year}_{day:03d}_{mission_no}_{seg_no}_dbd.dat'


def write_dat(folder, name, script, t):
    os.makedirs(folder, exist_ok=True)
    stamp = t.strftime('%a_%b_%d_%H:%M:%S_%Y').replace('_0', '__', 1) if t.day < 10 else t.strftime('%a_%b_%d_%H:%M:%S_%Y')
    tags = [
        ('dbd_label', 'DBD_ASC(dinkum_binary_data_ascii)file'), ('encoding_ver', '2'),
        ('num_ascii_tags', '14'), ('all_sensors', '0'), ('filename', name[:-8].replace('_', '-')),
        ('the8x3_filename', '00000000'), ('filename_extension', 'dbd'), ('filename_label', 'x'),
        ('mission_name', script), ('fileopen_time', stamp), ('sensors_per_cycle', '3'),
        ('num_label_lines', '3'), ('num_segments', '1'), ('segment_filename_0', 'x'),
    ]
    with open(os.path.join(folder, name), 'w', encoding='latin-1') as f:
        f.write(''.join(f'{k}: {v}\n' for k, v in tags))
        f.write('m_present_time m_depth m_lat\nsec m lat\n8 4 8\n1 2 3\n')


def T(*a):
    return datetime.datetime(*a)


class Folder:
    """A temporary BASE_DIR with dat_files/<dep>/{merged_data,flight_data} (+ NetCDF dirs)."""

    def __init__(self, dep, files, flight=True):
        self.root = tempfile.mkdtemp(prefix='mission_select_')
        self.dep = dep
        self.dat = os.path.join(self.root, 'dat_files', dep)
        self.nc = os.path.join(self.root, 'gncutils_slocum_nc_output', dep)
        self.names = []
        for glider, script, t, mno, sno in files:
            n = dat_name(glider, t, mno, sno)
            self.names.append(n)
            write_dat(os.path.join(self.dat, 'merged_data'), n, script, t)
            if flight:
                write_dat(os.path.join(self.dat, 'flight_data'), n, script, t)

    def records(self):
        return ms.scan(self.dat)

    def main(self, folder='merged_data'):
        d = os.path.join(self.dat, folder)
        return sorted(n for n in os.listdir(d) if n.endswith('.dat'))

    def excluded(self, folder='merged_data'):
        d = os.path.join(self.dat, folder, SUB)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def kept(p):
    return [f['file'] for f in p['files'] if f['keep']]


def dropped(p):
    return [f['file'] for f in p['files'] if not f['keep']]


# ── Scenarios modelled on real deployments ────────────────────────────────────
# uvi_01-20230921T1324: bench tests as unit_1108, a sci_on check, od5 at launch, deep.mi,
# the 1k_n mission, then astock bench tests in 2024 with no further od.
DEP_1324 = 'uvi_01-20230921T1324'
FILES_1324 = [
    ('unit_1108', 'lowpow.mi',  T(2023, 7, 12, 14, 16, 59), 0, 0),
    ('unit_1108', 'ctdon.mi',   T(2023, 7, 17, 15, 38, 18), 1, 0),
    ('uvi_01',    'sci_on.mi',  T(2023, 9, 19, 14, 28, 1),  0, 0),
    ('uvi_01',    'od5.mi',     T(2023, 9, 21, 13, 14, 39), 0, 0),
    ('uvi_01',    'deep.mi',    T(2023, 9, 21, 13, 24, 43), 1, 0),
] + [  # the mission: a segment every 12 h, Sep 21 → Oct 23
    ('uvi_01',    '1k_n.mi',    T(2023, 9, 21, 14, 5, 14) + datetime.timedelta(hours=12 * k), 2, k)
    for k in range(65)
] + [
    ('uvi_01',    'astock.mi',  T(2024, 3, 8, 18, 30, 53),  0, 0),
    ('uvi_01',    'astock.mi',  T(2024, 3, 11, 16, 56, 57), 0, 0),
]


class ProposeTests(unittest.TestCase):

    def tearDown(self):
        for f in getattr(self, '_folders', []):
            f.cleanup()

    def folder(self, dep, files, **kw):
        f = Folder(dep, files, **kw)
        self._folders = getattr(self, '_folders', []) + [f]
        return f

    def test_header_parsing(self):
        f = self.folder(DEP_1324, FILES_1324[:4])
        recs = f.records()
        self.assertEqual(len(recs), 4)
        r = [x for x in recs if x['mission_name'] == 'od5.mi'][0]
        self.assertEqual(r['fileopen'], T(2023, 9, 21, 13, 14, 39))
        self.assertEqual(r['glider'], 'uvi_01')
        self.assertEqual(r['where'], {'merged_data': ['main'], 'flight_data': ['main']})
        self.assertEqual(ms.parse_fileopen('Fri_Mar__8_18:30:53_2024'), T(2024, 3, 8, 18, 30, 53))

    def test_script_list_and_od5_default(self):
        f = self.folder(DEP_1324, FILES_1324)
        recs = f.records()
        scripts = {s['script']: s['count'] for s in ms.list_scripts(recs)}
        self.assertEqual(scripts['1k_n.mi'], 65)
        self.assertEqual(scripts['astock.mi'], 2)
        self.assertEqual(ms.default_script(recs, DEP_1324), 'od5.mi')

    def test_single_mission_with_bench_tests_either_side(self):
        f = self.folder(DEP_1324, FILES_1324)
        p = ms.propose(f.records(), DEP_1324, 'od5.mi')
        self.assertEqual(p['start'], '2023-09-21 13:14:39')
        self.assertEqual(kept(p), f.names[3:-2])    # od5, deep and the 65 1k_n files
        self.assertEqual(dropped(p), f.names[:3] + f.names[-2:])
        self.assertIn('gap', p['end_reason'])          # the 2024 files are cut by the long gap
        reasons = {f_['file']: f_['reason'] for f_ in p['files']}
        self.assertIn('before the mission start', reasons[f.names[0]])

    def test_od_without_number_is_default(self):
        files = [('uvi_02', 'lowpow.mi', T(2023, 10, 31, 15, 52), 0, 0),
                 ('uvi_02', 'od.mi',     T(2023, 11, 2, 13, 1, 20), 0, 0),
                 ('uvi_02', 'od.mi',     T(2023, 11, 2, 14, 42, 21), 1, 0),
                 ('uvi_02', '1k_n.mi',   T(2023, 11, 2, 15, 30), 2, 0),
                 ('uvi_02', '1k_n.mi',   T(2023, 11, 20, 1, 0), 2, 200)]
        dep = 'uvi_02-20231102T1447'
        f = self.folder(dep, files)
        recs = f.records()
        self.assertEqual(ms.default_script(recs, dep), 'od.mi')
        p = ms.propose(recs, dep, 'od.mi', gap_days=0)
        # two od.mi less than 3 h apart = one launch; start at the first of them
        self.assertEqual(p['start'], '2023-11-02 13:01:20')
        self.assertEqual(dropped(p), [f.names[0]])
        # 13:01 is 1h46 before the name time, but the run's 14:42 od.mi is 5 min from it: no start warning
        self.assertEqual(p['warnings'], ['Only 4 file(s) would be kept.'])

    def test_repeated_restarts_start_at_first(self):
        base = T(2026, 1, 14, 18, 7, 46)
        files = [('uvi_01', 'od5.mi', base + datetime.timedelta(minutes=m), i, 0)
                 for i, m in enumerate((0, 5, 11, 27, 39, 43, 51))]
        files += [('uvi_01', '1k_n.mi', T(2026, 1, 14, 19, 40), 7, 0),
                  ('uvi_01', '1k_n.mi', T(2026, 2, 1, 0, 0), 7, 100)]
        dep = 'uvi_01-20260114T1932'
        f = self.folder(dep, files)
        p = ms.propose(f.records(), dep, 'od5.mi', gap_days=0)
        self.assertEqual(p['start'], '2026-01-14 18:07:46')
        self.assertEqual(p['excluded'], 0)

    def test_folder_with_earlier_mission(self):
        # uvi_02-20250306T1911 holds all of the earlier 1347 mission too
        files = [('uvi_02', 'od5.mi',  T(2025, 2, 11, 13, 38, 16), 1, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 2, 11, 14, 30), 2, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 3, 4, 14, 0), 2, 250),
                 ('uvi_02', 'od5.mi',  T(2025, 3, 6, 19, 6, 12), 0, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 3, 6, 20, 0), 1, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 3, 24, 20, 0), 1, 200)]
        dep = 'uvi_02-20250306T1911'
        f = self.folder(dep, files)
        p = ms.propose(f.records(), dep, 'od5.mi', gap_days=0)
        self.assertEqual(p['start'], '2025-03-06 19:06:12')
        self.assertEqual(dropped(p), f.names[:3])
        self.assertEqual(kept(p), f.names[3:])

    def test_next_od_ends_mission(self):
        # uvi_02-20241105T1313: a second od.mi in Feb 2025 is the next launch
        files = [('uvi_02', 'od.mi',   T(2024, 11, 5, 13, 5, 55), 0, 0),
                 ('uvi_02', '1k_n.mi', T(2024, 11, 5, 14, 0), 1, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 2, 3, 0, 0), 1, 400),
                 ('uvi_02', 'od.mi',   T(2025, 2, 4, 19, 26, 24), 5, 0),
                 ('uvi_02', '1k_n.mi', T(2025, 2, 4, 20, 0), 6, 0)]
        dep = 'uvi_02-20241105T1313'
        f = self.folder(dep, files)
        p = ms.propose(f.records(), dep, 'od.mi', gap_days=0)
        self.assertEqual(dropped(p), f.names[3:])
        self.assertIn('next "od.mi"', p['end_reason'])

    def test_next_deployment_ends_mission(self):
        files = [('uvi_01', 'od5.mi',  T(2024, 8, 9, 13, 29, 39), 1, 0),
                 ('uvi_01', '1k_n.mi', T(2024, 8, 9, 14, 0), 2, 0),
                 ('uvi_01', 'deep.mi', T(2024, 8, 28, 13, 40), 0, 0)]   # next deployment's dive, no od
        dep = 'uvi_01-20240809T1334'
        f = self.folder(dep, files)
        nxt = ms.next_deployment(dep, ['uvi_01-20240828T1337', 'uvi_02-20240810T0000', dep, 'uvi_01-20240101T0000'])
        self.assertEqual(nxt, ('uvi_01-20240828T1337', T(2024, 8, 28, 13, 37)))
        p = ms.propose(f.records(), dep, 'od5.mi', next_deployment=nxt, gap_days=0)
        self.assertEqual(dropped(p), [f.names[2]])
        self.assertIn('next deployment uvi_01-20240828T1337', p['end_reason'])

    def test_user_chosen_script_name(self):
        files = [('glid', 'bench.mi',  T(2025, 5, 1, 10, 0), 0, 0),
                 ('glid', 'launch.mi', T(2025, 5, 3, 9, 55), 1, 0),
                 ('glid', 'survey.mi', T(2025, 5, 3, 10, 30), 2, 0)]
        dep = 'glid-20250503T1000'
        f = self.folder(dep, files)
        recs = f.records()
        self.assertIsNone(ms.default_script(recs, dep))
        p = ms.propose(recs, dep, 'LAUNCH.MI')          # case-insensitive
        self.assertEqual(dropped(p), [f.names[0]])

    def test_no_start_script_found_falls_back_to_name_time(self):
        files = [('uvi_01', 'lowpow.mi', T(2025, 1, 1, 0, 0), 0, 0),
                 ('uvi_01', '1k_n.mi',   T(2025, 1, 5, 12, 0), 1, 0)]
        dep = 'uvi_01-20250105T1100'
        f = self.folder(dep, files)
        p = ms.propose(f.records(), dep, 'od5.mi')
        self.assertEqual(p['start'], '2025-01-05 11:00:00')
        self.assertEqual(kept(p), [f.names[1]])
        self.assertTrue(any('No "od5.mi" file near' in w for w in p['warnings']))

    def test_flags_and_overrides(self):
        files = [('uvi_01',    'od5.mi',    T(2025, 6, 1, 12, 0), 0, 0),
                 ('unit_9999', '1k_n.mi',   T(2025, 6, 1, 13, 0), 1, 0),
                 ('uvi_01',    'lowpow.mi', T(2025, 6, 2, 13, 0), 2, 0)]
        dep = 'uvi_01-20250601T1205'
        f = self.folder(dep, files)
        p = ms.propose(f.records(), dep, 'od5.mi')
        flags = {x['file']: x['flags'] for x in p['files']}
        self.assertTrue(any('unit_9999' in s for s in flags[f.names[1]]))
        self.assertTrue(any('bench-test' in s for s in flags[f.names[2]]))
        self.assertTrue(any('look unusual' in w for w in p['warnings']))
        p2 = ms.propose(f.records(), dep, 'od5.mi', exclude=[f.names[2]], include=[])
        self.assertEqual(dropped(p2), [f.names[2]])
        self.assertEqual([x['reason'] for x in p2['files'] if x['file'] == f.names[2]], ['excluded by user (automatic: within the mission)'])

    def test_reason_returns_when_user_undoes_a_choice(self):
        f = Folder(DEP_1324, FILES_1324)
        self.addCleanup(f.cleanup)
        def row(name, **k):
            return next((x['keep'], x['auto_keep'], x['reason'])
                        for x in ms.propose(f.records(), DEP_1324, 'od5.mi', **k)['files'] if x['file'] == name)
        out, inside = f.names[0], f.names[5]
        auto_out, auto_in = row(out), row(inside)
        self.assertIn('before the mission start', auto_out[2])
        self.assertEqual(row(out, include=[out]), (True, False, f'kept by user (automatic: {auto_out[2]})'))
        self.assertEqual(row(out, exclude=[out]), auto_out)         # ticked, then unticked
        self.assertEqual(row(inside, exclude=[inside]), (False, True, f'excluded by user (automatic: {auto_in[2]})'))
        self.assertEqual(row(inside, include=[inside]), auto_in)    # unticked, then ticked


    def test_kept_window_follows_user_changes(self):
        f = Folder(DEP_1324, FILES_1324)
        self.addCleanup(f.cleanup)
        opened = {x['file']: x['fileopen'] for x in ms.propose(f.records(), DEP_1324, 'od5.mi')['files']}
        auto = kept(ms.propose(f.records(), DEP_1324, 'od5.mi'))
        p = ms.propose(f.records(), DEP_1324, 'od5.mi')
        self.assertEqual((p['kept_first'], p['kept_last']), (opened[auto[0]], opened[auto[-1]]))
        self.assertLess(p['kept_last'], p['end'])               # end is the first file cut, not kept
        p = ms.propose(f.records(), DEP_1324, 'od5.mi', exclude=[auto[0], auto[-1]])
        self.assertEqual((p['kept_first'], p['kept_last']), (opened[auto[1]], opened[auto[-2]]))
        p = ms.propose(f.records(), DEP_1324, 'od5.mi', include=f.names)
        self.assertEqual((p['kept_first'], p['kept_last']), (min(opened.values()), max(opened.values())))
        p = ms.propose(f.records(), DEP_1324, 'od5.mi', exclude=f.names)
        self.assertEqual((p['kept_first'], p['kept_last']), (None, None))


class ApplyTests(unittest.TestCase):

    def setUp(self):
        self.f = Folder(DEP_1324, FILES_1324)
        # NetCDFs already made from every segment, as on beluga before this stage existed
        for sub in ms.TRAJ_NC_FOLDERS:
            os.makedirs(os.path.join(self.f.nc, sub))
            for n in self.f.names:
                open(os.path.join(self.f.nc, sub, n[:-4] + '.nc'), 'w').close()
        os.makedirs(os.path.join(self.f.nc, 'profile'))
        self.profiles = {'uvi_01_20230712T142000Z_delayed.nc': False,   # bench test
                         'uvi_01_20230921T150000Z_delayed.nc': True,
                         'uvi_01_20231015T000000Z_delayed.nc': True,
                         'uvi_01_20240308T183500Z_delayed.nc': False}   # 2024 bench test
        for n in self.profiles:
            open(os.path.join(self.f.nc, 'profile', n), 'w').close()

    def tearDown(self):
        self.f.cleanup()

    def test_apply_moves_dat_and_netcdf(self):
        p = ms.propose(self.f.records(), DEP_1324, 'od5.mi')
        moved = ms.apply(p, self.f.dat, self.f.nc)
        for folder in ms.DAT_FOLDERS:
            self.assertEqual(self.f.main(folder), sorted(kept(p)))
            self.assertEqual(self.f.excluded(folder), sorted(dropped(p)))
        for sub in ms.TRAJ_NC_FOLDERS:
            left = sorted(os.listdir(os.path.join(self.f.nc, sub)))
            self.assertEqual([n for n in left if n.endswith('.nc')], sorted(n[:-4] + '.nc' for n in kept(p)))
        pdir = os.path.join(self.f.nc, 'profile')
        self.assertEqual(sorted(n for n in os.listdir(pdir) if n.endswith('.nc')),
                         sorted(n for n, k in self.profiles.items() if k))
        self.assertEqual(sorted(os.listdir(os.path.join(pdir, SUB))),
                         sorted(n for n, k in self.profiles.items() if not k))
        self.assertEqual(moved['dat_excluded'], 2 * len(dropped(p)))
        self.assertEqual(moved['nc_excluded'], 2 * len(dropped(p)) + 2)
        man = ms.load_manifest(self.f.dat)
        self.assertEqual(man['start_script'], 'od5.mi')
        self.assertEqual(man['excluded'], len(dropped(p)))

    def test_reapply_with_other_choice_restores(self):
        ms.apply(ms.propose(self.f.records(), DEP_1324, 'od5.mi'), self.f.dat, self.f.nc)
        recs = self.f.records()
        self.assertTrue(any('excluded' in r['where']['merged_data'] for r in recs))
        p_all = ms.propose(recs, DEP_1324, 'od5.mi', include=[r['file'] for r in recs])
        moved = ms.apply(p_all, self.f.dat, self.f.nc)
        self.assertEqual(self.f.main(), sorted(self.f.names))
        self.assertEqual(self.f.excluded(), [])
        self.assertEqual(moved['dat_excluded'], 0)
        self.assertGreater(moved['dat_restored'], 0)
        self.assertEqual(sorted(n for n in os.listdir(os.path.join(self.f.nc, 'profile')) if n.endswith('.nc')),
                         sorted(self.profiles))

    def test_reconversion_duplicates(self):
        """Re-running Stage 1a writes excluded files back into the main folder."""
        p = ms.propose(self.f.records(), DEP_1324, 'od5.mi')
        ms.apply(p, self.f.dat, self.f.nc)
        out = dropped(p)[0]
        merged = os.path.join(self.f.dat, 'merged_data')
        shutil.copy2(os.path.join(merged, SUB, out), os.path.join(merged, out))  # "re-converted"
        with open(os.path.join(merged, out), 'a') as fh:
            fh.write('9 9 9\n')                                                    # newer content
        ms.apply(ms.propose(self.f.records(), DEP_1324, 'od5.mi'), self.f.dat, self.f.nc)
        self.assertNotIn(out, self.f.main())
        with open(os.path.join(merged, SUB, out)) as fh:
            self.assertTrue(fh.read().endswith('9 9 9\n'))                          # newest copy kept
        # …and if the user now keeps it, the fresh main copy wins and the stale one goes
        shutil.copy2(os.path.join(merged, SUB, out), os.path.join(merged, out))
        recs = self.f.records()
        ms.apply(ms.propose(recs, DEP_1324, 'od5.mi', include=[out]), self.f.dat, self.f.nc)
        self.assertIn(out, self.f.main())
        self.assertNotIn(out, self.f.excluded())


# ── Server endpoints and stage rules ──────────────────────────────────────────
server = None
BASE = None


def setUpModule():
    global server, BASE
    BASE = tempfile.mkdtemp(prefix='mission_select_base_')
    argv = sys.argv
    sys.argv = ['server.py', BASE, '5998']
    try:
        spec = importlib.util.spec_from_file_location(
            'glider_server_mission_select', os.path.join(REPO, 'electron_app', 'python', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
    finally:
        sys.argv = argv
    server.BASE_DIR = BASE


def tearDownModule():
    shutil.rmtree(BASE, ignore_errors=True)


class EndpointTests(unittest.TestCase):

    def setUp(self):
        for d in ('dat_files', 'incoming_data', 'gncutils_slocum_nc_output', 'deployments'):
            shutil.rmtree(os.path.join(BASE, d), ignore_errors=True)
        self.dep = DEP_1324
        os.makedirs(os.path.join(BASE, 'incoming_data', self.dep))
        os.makedirs(os.path.join(BASE, 'incoming_data', 'uvi_01-20240809T1334'))   # next deployment
        for glider, script, t, mno, sno in FILES_1324:
            n = dat_name(glider, t, mno, sno)
            for folder in ms.DAT_FOLDERS:
                write_dat(os.path.join(BASE, 'dat_files', self.dep, folder), n, script, t)
        self.client = server.app.test_client()
        self.dep_dir = server._dep_dir(self.dep)

    def status(self, stage):
        return (server.load_state(self.dep_dir).get(stage) or {}).get('status', 'not_run')

    def test_stage_listed_between_1b_and_2a(self):
        st = self.client.get('/api/state').get_json()
        i = st['stages'].index('select_mission_data')
        self.assertEqual(st['stages'][i - 1], 'dbd_to_dat_flight')
        self.assertEqual(st['stages'][i + 1], 'dat_to_profile_nc')
        self.assertTrue(st['stage_info']['select_mission_data']['interactive'])

    def test_analyze_does_not_move_anything(self):
        r = self.client.post(f'/api/deployment/{self.dep}/mission-select/analyze', json={})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d['proposal']['start_script'], 'od5.mi')
        self.assertEqual(d['proposal']['excluded'], 5)
        self.assertIn('od5.mi', [s['script'] for s in d['scripts']])
        self.assertFalse(os.path.isdir(os.path.join(BASE, 'dat_files', self.dep, 'merged_data', SUB)))
        self.assertEqual(self.status('select_mission_data'), 'not_run')

    def test_apply_then_stage2_allowed_and_reconvert_resets(self):
        # Stage 2 is blocked until 1c is done
        r = self.client.post(f'/api/deployment/{self.dep}/run/dat_to_profile_nc')
        self.assertEqual(r.status_code, 409)
        self.assertIn('Select Mission Data', r.get_json()['error'])
        r = self.client.post(f'/api/deployment/{self.dep}/mission-select/apply', json={'script': 'od5.mi'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()['excluded'], 5)
        self.assertEqual(self.status('select_mission_data'), 'done')
        self.assertEqual(len(os.listdir(os.path.join(BASE, 'dat_files', self.dep, 'flight_data', SUB))), 5)
        # A finished re-conversion (Stage 1a/1b) makes the selection stale
        server._after_stage_done(self.dep_dir, 'dbd_to_dat')
        self.assertEqual(self.status('select_mission_data'), 'not_run')
        # other stages finishing don't touch it
        server.set_stage_status(self.dep_dir, 'select_mission_data', 'done')
        server._after_stage_done(self.dep_dir, 'dat_to_profile_nc')
        self.assertEqual(self.status('select_mission_data'), 'done')

    def test_keep_all(self):
        self.client.post(f'/api/deployment/{self.dep}/mission-select/apply', json={'script': 'od5.mi'})
        r = self.client.post(f'/api/deployment/{self.dep}/mission-select/apply', json={'keep_all': True})
        self.assertEqual(r.get_json()['excluded'], 0)
        self.assertEqual(len([n for n in os.listdir(os.path.join(BASE, 'dat_files', self.dep, 'merged_data'))
                              if n.endswith('.dat')]), len(FILES_1324))

    def _set_done(self, *stages):
        for s in stages:
            server.set_stage_status(self.dep_dir, s, 'done')

    def _apply(self, body):
        r = self.client.post(f'/api/deployment/{self.dep}/mission-select/apply', json=body)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def test_restoring_files_resets_stage2(self):
        self._apply({'script': 'od5.mi'})                       # 5 files out
        self._set_done('dat_to_profile_nc', 'dat_to_trajectory_nc', 'dat_to_trajectory_flight_nc', 'qc')
        d = self._apply({'keep_all': True})                     # they come back
        self.assertEqual(d['moved']['restored_by_folder'], {'merged_data': 5, 'flight_data': 5})
        self.assertEqual(sorted(d['reset_stages']),
                         ['dat_to_profile_nc', 'dat_to_trajectory_flight_nc', 'dat_to_trajectory_nc'])
        self.assertEqual(len(d['reset_labels']), 3)
        for s in ('dat_to_profile_nc', 'dat_to_trajectory_nc', 'dat_to_trajectory_flight_nc'):
            self.assertEqual(self.status(s), 'not_run')
        self.assertEqual(self.status('qc'), 'done')             # only the Stage 2 steps
        self.assertEqual(self.status('select_mission_data'), 'done')

    def test_excluding_only_does_not_reset_stage2(self):
        self._set_done('dat_to_profile_nc', 'dat_to_trajectory_nc', 'dat_to_trajectory_flight_nc')
        d = self._apply({'script': 'od5.mi'})
        self.assertEqual(d['moved']['dat_excluded'], 10)
        self.assertEqual(d['reset_stages'], [])
        self.assertEqual(self.status('dat_to_profile_nc'), 'done')

    def test_flight_only_restore_resets_only_2c(self):
        shutil.rmtree(os.path.join(BASE, 'dat_files', self.dep, 'merged_data'))   # 1a not run yet
        self._apply({'script': 'od5.mi'})
        self._set_done('dat_to_trajectory_flight_nc')
        d = self._apply({'keep_all': True})
        self.assertEqual(d['reset_stages'], ['dat_to_trajectory_flight_nc'])

    def test_restore_does_not_reset_stages_never_run(self):
        self._apply({'script': 'od5.mi'})
        d = self._apply({'keep_all': True})
        self.assertEqual(d['reset_stages'], [])

    def _qc_flag(self):
        return self.client.get(f'/api/deployment/{self.dep}/state').get_json()['qc_flag']

    def _qc_ran(self, when):
        st = server.load_state(self.dep_dir)
        st['qc'] = {'status': 'done', 'timestamp': when, 'started_at': when, 'finished_at': when}
        sys.modules[server.load_state.__module__].save_state(self.dep_dir, st)

    def test_qc_flag_when_selection_changes_after_qc(self):
        self.assertIsNone(self._qc_flag())
        self._apply({'script': 'od5.mi'})
        self.assertIsNone(self._qc_flag())                      # QC never ran
        self._qc_ran('2020-01-01T00:00:00')
        self.assertTrue(self._qc_flag()['changed_at'])
        self.assertEqual(self.status('qc'), 'done')             # flagged, not reset
        self._apply({'script': 'od5.mi'})                       # nothing moves: flag must survive
        self.assertTrue(self._qc_flag()['changed_at'])
        self._qc_ran('2099-01-01T00:00:00')                     # QC re-run afterwards
        self.assertIsNone(self._qc_flag())

    def test_qc_flag_ignores_flight_only_changes(self):
        shutil.rmtree(os.path.join(BASE, 'dat_files', self.dep, 'merged_data'))
        self._qc_ran('2020-01-01T00:00:00')
        self._apply({'script': 'od5.mi'})
        self.assertIsNone(self._qc_flag())

    def test_qc_flag_counts_leftover_profiles(self):
        pdir = os.path.join(BASE, 'gncutils_slocum_nc_output', self.dep, 'profile')
        out = os.path.join(self.dep_dir, 'data', 'out', 'nc', 'sci-profile', 'delayed')
        for d in (pdir, out):
            os.makedirs(d)
            for n in ('uvi_01_20230712T142000Z_delayed.nc', 'uvi_01_20231001T000000Z_delayed.nc'):
                open(os.path.join(d, n), 'w').close()
        self._apply({'script': 'od5.mi'})
        self._qc_ran('2099-01-01T00:00:00')                     # re-running does not clear it
        self.assertEqual(self._qc_flag(), {'changed_at': None, 'leftover': 1})
        os.remove(os.path.join(out, 'uvi_01_20230712T142000Z_delayed.nc'))
        self.assertIsNone(self._qc_flag())

    def test_cannot_run_interactive_stage(self):
        r = self.client.post(f'/api/deployment/{self.dep}/run/select_mission_data')
        self.assertEqual(r.status_code, 400)

    def test_no_dat_files(self):
        shutil.rmtree(os.path.join(BASE, 'dat_files', self.dep))
        r = self.client.post(f'/api/deployment/{self.dep}/mission-select/analyze', json={})
        self.assertEqual(r.status_code, 409)

    def test_bad_deployment_name(self):
        r = self.client.post('/api/deployment/not-a-deployment/mission-select/apply', json={})
        self.assertEqual(r.status_code, 400)


if __name__ == '__main__':
    unittest.main()
