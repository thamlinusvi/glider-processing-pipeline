"""
Stage 1c — Select Mission Data.

An incoming_data/<dep> folder often holds Slocum files from more than one mission: bench
tests before launch, earlier deployments still on the glider's card, or later tests. After
Stages 1a/1b convert everything to DAT, this stage decides which DAT files belong to the
deployment and moves the rest into a `data_not_from_mission/` subfolder of the folder they
came from. Stages 2a/2b/2c read `<folder>/*.dat` (non-recursive), so moved files are left
out with no change to those stages. Nothing is deleted, and re-running the stage moves files
back if the selection changes.

How the window is chosen (whole files only — a file is kept or moved as a unit):
  * Start: the user picks the mission script that marks a launch (default: the `od*.mi`
    script — `od.mi`, `od5.mi`, …). The start is the first file of the run of that script
    closest to the deployment-name time (the name's timestamp is the in-water time, UTC).
    A "run" is consecutive files of that script less than RUN_GAP apart (launches are often
    restarted several times).
  * End: the earliest of the next run of the same script (the next launch), the next
    deployment of the same glider, and the first gap longer than gap_days between files.
  * Checks that only warn: start far from the name time, a different glider name, bench-test
    scripts inside the window, very few files kept.

Times come from each DAT header's `fileopen_time` (glider clock, UTC), so only headers are
read — fast even for very large DAT files.
"""
import datetime
import json
import os
import re
import shutil

SUBDIR          = 'data_not_from_mission'
DAT_FOLDERS     = ('merged_data', 'flight_data')
TRAJ_NC_FOLDERS = ('trajectory_science', 'trajectory_flight')
PROFILE_NC      = 'profile'
MANIFEST        = 'mission_selection.json'

OD_RE           = re.compile(r'^od\d*\.mi$', re.I)
SEGMENT_RE      = re.compile(r'^(?P<glider>.+?)_(?P<year>\d{4})_(?P<day>\d{3})_\d+_\d+')
PROFILE_TS_RE   = re.compile(r'_(\d{8}T\d{6})Z_')
BENCH_SCRIPTS   = {'lowpow.mi', 'nolowpow.mi', 'astock.mi', 'status.mi', 'sci_on.mi', 'ctdon.mi'}

RUN_GAP          = datetime.timedelta(hours=3)    # files of the start script closer than this = one launch
START_BEFORE     = datetime.timedelta(hours=12)   # search window for the start, around the name time
START_AFTER      = datetime.timedelta(hours=2)
START_WARN       = datetime.timedelta(hours=1)    # warn if the chosen start is further than this
DEFAULT_GAP_DAYS = 3
FEW_FILES        = 5


# ── Reading DAT headers ───────────────────────────────────────────────────────
def parse_fileopen(text):
    """'Thu_Sep_21_13:14:39_2023' (or 'Fri_Mar__8_…') -> datetime, else None."""
    if not text:
        return None
    try:
        return datetime.datetime.strptime(re.sub(r'_+', '_', text.strip()), '%a_%b_%d_%H:%M:%S_%Y')
    except ValueError:
        return None


def read_dat_header(path, max_lines=40):
    """Return {key: value} from a DAT (dba ASCII) file's header lines."""
    hdr = {}
    with open(path, 'r', encoding='latin-1', errors='replace') as f:
        for i, line in enumerate(f):
            if i >= max_lines or ':' not in line:
                break
            k, v = line.split(':', 1)
            hdr[k.strip()] = v.strip()
            if 'num_ascii_tags' in hdr and i + 1 >= _int(hdr['num_ascii_tags'], max_lines):
                break
    return hdr


def _int(s, default):
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def deployment_time(dep):
    """'uvi_01-20230921T1324' -> datetime(2023, 9, 21, 13, 24), else None."""
    m = re.search(r'-(\d{8}T\d{4})$', dep or '')
    return datetime.datetime.strptime(m.group(1), '%Y%m%dT%H%M') if m else None


def scan(dat_root):
    """
    Read every DAT file under dat_files/<dep>/{merged_data,flight_data} and their
    data_not_from_mission subfolders. Returns one record per segment (file name), with the
    folders it appears in. Merged and flight DATs of one segment share a file name and are
    always kept or moved together.
    """
    segs = {}
    for folder in DAT_FOLDERS:
        for loc, d in (('main', os.path.join(dat_root, folder)),
                       ('excluded', os.path.join(dat_root, folder, SUBDIR))):
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if not name.lower().endswith('.dat'):
                    continue
                rec = segs.get(name)
                if rec is None:
                    hdr = read_dat_header(os.path.join(d, name))
                    m = SEGMENT_RE.match(name)
                    rec = segs[name] = {
                        'file':         name,
                        'mission_name': hdr.get('mission_name', ''),
                        'fileopen':     parse_fileopen(hdr.get('fileopen_time')),
                        'glider':       m.group('glider') if m else '',
                        'where':        {},
                    }
                rec['where'].setdefault(folder, []).append(loc)
    return sorted(segs.values(), key=lambda r: (r['fileopen'] is None, r['fileopen'] or datetime.datetime.min, r['file']))


# ── Choosing what to keep ─────────────────────────────────────────────────────
def list_scripts(records):
    """Mission scripts found, with file count and first/last file time, oldest first."""
    out = {}
    for r in records:
        s = r['mission_name'] or '(none)'
        e = out.setdefault(s, {'script': s, 'count': 0, 'first': None, 'last': None})
        e['count'] += 1
        t = r['fileopen']
        if t:
            e['first'] = min(e['first'], t) if e['first'] else t
            e['last']  = max(e['last'], t) if e['last'] else t
    return sorted(out.values(), key=lambda e: (e['first'] is None, e['first'] or datetime.datetime.min))


def default_script(records, dep):
    """The od*.mi script whose file is closest to the deployment-name time, else None."""
    t0 = deployment_time(dep)
    ods = [r for r in records if OD_RE.match(r['mission_name'] or '') and r['fileopen']]
    if not ods:
        return None
    if t0:
        ods.sort(key=lambda r: abs((r['fileopen'] - t0).total_seconds()))
    return ods[0]['mission_name']


def _runs(times):
    """Group sorted datetimes into runs where neighbours are < RUN_GAP apart."""
    runs = []
    for t in times:
        if runs and t - runs[-1][-1] < RUN_GAP:
            runs[-1].append(t)
        else:
            runs.append([t])
    return runs


def next_deployment(dep, all_deps):
    """(name, start) of the same glider's next deployment in all_deps, else None."""
    glider, t0 = (dep or '').split('-')[0], deployment_time(dep)
    later = sorted((deployment_time(d), d) for d in all_deps
                   if d.split('-')[0] == glider and deployment_time(d) and t0 and deployment_time(d) > t0)
    return (later[0][1], later[0][0]) if later else None


def propose(records, dep, start_script, next_deployment=None,
            gap_days=DEFAULT_GAP_DAYS, include=(), exclude=()):
    """
    Decide keep/exclude for every segment. Returns a dict with 'start', 'end', 'files'
    (each with 'keep' and 'reason'), 'warnings' and counts. `next_deployment` is
    (name, start datetime) from next_deployment(). `include`/`exclude` are file names the
    user forced either way; they override the automatic decision.
    """
    t0       = deployment_time(dep)
    glider   = (dep or '').split('-')[0]
    warnings = []
    gap      = datetime.timedelta(days=gap_days) if gap_days else None
    script_l = (start_script or '').lower()

    dated = [r for r in records if r['fileopen']]
    cand  = sorted(r['fileopen'] for r in dated if (r['mission_name'] or '').lower() == script_l)
    runs  = _runs(cand)

    start = None
    run_i = None
    if runs and t0:
        near = [i for i, run in enumerate(runs)
                if any(t0 - START_BEFORE <= t <= t0 + START_AFTER for t in run)]
        if near:
            run_i = min(near, key=lambda i: min(abs((t - t0).total_seconds()) for t in runs[i]))
            start = runs[run_i][0]
    if start is None:
        if start_script:
            warnings.append(f'No "{start_script}" file near the deployment time '
                            f'({_fmt(t0)}); using the deployment time as the start.')
        start = t0
    else:
        nearest = min(runs[run_i], key=lambda t: abs((t - t0).total_seconds()))
        if abs(nearest - t0) > START_WARN:
            warnings.append(f'The nearest "{start_script}" file ({_fmt(nearest)}) is more than '
                            f'{int(START_WARN.total_seconds() // 3600)} h from the deployment time ({_fmt(t0)}).')

    # End candidates — the earliest wins.
    ends = []
    if run_i is not None and run_i + 1 < len(runs):
        ends.append((runs[run_i + 1][0], f'next "{start_script}" (next launch) at {_fmt(runs[run_i + 1][0])}'))
    elif run_i is None and start is not None:
        later = [run[0] for run in runs if run[0] > start + RUN_GAP]
        if later:
            ends.append((later[0], f'next "{start_script}" (next launch) at {_fmt(later[0])}'))
    if next_deployment and start and next_deployment[1] > start:
        ends.append((next_deployment[1], f'next deployment {next_deployment[0]} starts {_fmt(next_deployment[1])}'))
    if gap and start:
        after = [r['fileopen'] for r in dated if r['fileopen'] >= start]
        for a, b in zip(after, after[1:]):
            if b - a > gap:
                ends.append((b, f'{(b - a).days}-day gap in the data (after {_fmt(a)})'))
                break
    end, end_reason = min(ends, key=lambda e: e[0]) if ends else (None, '')

    inc, exc = set(include or ()), set(exclude or ())
    files = []
    for r in records:
        t = r['fileopen']
        if t is None:
            keep, reason = False, 'no readable fileopen_time in the header'
        elif start and t < start:
            keep, reason = False, f'before the mission start ({_fmt(start)})'
        elif end and t >= end:
            keep, reason = False, f'after the mission end: {end_reason}'
        else:
            keep, reason = True, 'within the mission'
        # A user choice only counts when it differs from the automatic one, so ticking and
        # unticking a file brings its original reason back.
        auto_keep = keep
        if r['file'] in inc and not auto_keep:
            keep, reason = True, f'kept by user (automatic: {reason})'
        elif r['file'] in exc and r['file'] not in inc and auto_keep:
            keep, reason = False, f'excluded by user (automatic: {reason})'
        flags = []
        if keep and r['glider'] and r['glider'] != glider:
            flags.append(f'glider name "{r["glider"]}" is not {glider}')
        if keep and (r['mission_name'] or '').lower() in BENCH_SCRIPTS:
            flags.append(f'"{r["mission_name"]}" is usually a bench-test script')
        files.append({'file': r['file'], 'mission_name': r['mission_name'],
                      'fileopen': _fmt(t), 'glider': r['glider'], 'keep': keep, 'auto_keep': auto_keep,
                      'reason': reason, 'flags': flags, 'where': r['where']})

    kept = [f for f in files if f['keep']]
    if len(kept) < FEW_FILES:
        warnings.append(f'Only {len(kept)} file(s) would be kept.')
    flagged = [f for f in kept if f['flags']]
    if flagged:
        warnings.append(f'{len(flagged)} kept file(s) look unusual — check the flagged rows.')
    kept_times = sorted(f['fileopen'] for f in kept if f['fileopen'])     # ISO-like: sorts by time

    return {
        'deployment':   dep,
        'start_script': start_script,
        'gap_days':     gap_days,
        'start':        _fmt(start),
        'end':          _fmt(end),
        'end_reason':   end_reason,
        # First/last file actually kept (user ticks included); start/end are the automatic rule.
        'kept_first':   kept_times[0] if kept_times else None,
        'kept_last':    kept_times[-1] if kept_times else None,
        'kept':         len(kept),
        'excluded':     len(files) - len(kept),
        'warnings':     warnings,
        'files':        files,
        'include':      sorted(inc),
        'exclude':      sorted(exc),
    }


def _fmt(t):
    return t.strftime('%Y-%m-%d %H:%M:%S') if t else None


def _parse(s):
    return datetime.datetime.strptime(s, '%Y-%m-%d %H:%M:%S') if s else None


# ── Applying ──────────────────────────────────────────────────────────────────
def _move(src, dst):
    """Move src to dst, replacing an older copy at dst. Returns True if a move happened."""
    if not os.path.isfile(src):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(src, dst)
    return True


def _place(folder, name, keep):
    """Put folder/name in the main folder (keep) or in folder/SUBDIR (exclude)."""
    main, sub = os.path.join(folder, name), os.path.join(folder, SUBDIR, name)
    if keep:
        if os.path.isfile(main):
            # A fresh copy from re-running Stage 1a/1b is already in place; the old
            # excluded copy is a stale duplicate of it.
            if os.path.isfile(sub):
                os.remove(sub)
            return False
        return _move(sub, main)
    if os.path.isfile(main):
        return _move(main, sub)          # replaces a stale excluded copy, if any
    return False


def apply(proposal, dat_root, nc_root):
    """
    Move files to match `proposal` (from propose()). DAT files in dat_root/{merged_data,
    flight_data}; NetCDFs already made from excluded segments in nc_root/{trajectory_*}
    (matched by segment name) and nc_root/profile (matched by profile time outside the
    kept window). Writes dat_root/mission_selection.json. Returns move counts.
    """
    moved = {'dat_excluded': 0, 'dat_restored': 0, 'nc_excluded': 0, 'nc_restored': 0,
             # DAT files moved back per folder: they have no NetCDFs yet if Stage 2 ran while
             # they were excluded, so the server resets that folder's Stage 2 steps.
             'restored_by_folder': {f: 0 for f in DAT_FOLDERS}}
    profile_changed = False      # merged_data DATs or profile NetCDFs moved (what Stage 4 uses)

    for f in proposal['files']:
        for folder in DAT_FOLDERS:
            if _place(os.path.join(dat_root, folder), f['file'], f['keep']):
                moved['dat_restored' if f['keep'] else 'dat_excluded'] += 1
                if folder == 'merged_data':
                    profile_changed = True
                if f['keep']:
                    moved['restored_by_folder'][folder] += 1
        nc_name = os.path.splitext(f['file'])[0] + '.nc'
        for folder in TRAJ_NC_FOLDERS:
            d = os.path.join(nc_root, folder)
            if os.path.isdir(d) and _place(d, nc_name, f['keep']):
                moved['nc_restored' if f['keep'] else 'nc_excluded'] += 1

    # Profile NetCDFs are named <glider>_<profile mean time>Z_<mode>.nc, not by segment,
    # so they are matched by time: outside [first kept file, end) means excluded.
    # The window comes from the files actually kept (user overrides included): from the
    # first kept file to the first excluded file after the last kept one.
    kept_times = sorted(_parse(f['fileopen']) for f in proposal['files'] if f['keep'] and f['fileopen'])
    lo = kept_times[0] if kept_times else None
    later_out = sorted(_parse(f['fileopen']) for f in proposal['files']
                       if not f['keep'] and f['fileopen'] and kept_times and _parse(f['fileopen']) > kept_times[-1])
    hi = later_out[0] if later_out else None
    pdir = os.path.join(nc_root, PROFILE_NC)
    if os.path.isdir(pdir):
        names = set(os.listdir(pdir))
        if os.path.isdir(os.path.join(pdir, SUBDIR)):
            names |= set(os.listdir(os.path.join(pdir, SUBDIR)))
        for name in sorted(n for n in names if n.endswith('.nc')):
            m = PROFILE_TS_RE.search(name)
            if not m:
                continue
            t = datetime.datetime.strptime(m.group(1), '%Y%m%dT%H%M%S')
            keep = lo is not None and t >= lo and (hi is None or t < hi)
            if _place(pdir, name, keep):
                moved['nc_restored' if keep else 'nc_excluded'] += 1
                profile_changed = True

    now = datetime.datetime.now().isoformat(timespec='seconds')
    prev = load_manifest(dat_root) or {}
    manifest = dict(proposal, applied_at=now, moved=moved,
                    profile_data_changed_at=now if profile_changed else prev.get('profile_data_changed_at'))
    with open(os.path.join(dat_root, MANIFEST), 'w', encoding='utf-8') as fh:
        json.dump(manifest, fh, indent=2)
    return moved


def load_manifest(dat_root):
    p = os.path.join(dat_root, MANIFEST)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def qc_flag(qc_entry, dat_root, nc_root, qc_dir):
    """
    Is the Stage 4 output out of step with the Stage 1c selection? Read-only.
      changed_at: when 1c last moved profile data, if that was after QC started, else None
      leftover:   QC'd profiles in qc_dir whose source profile 1c has moved out. Re-running
                  Stage 4 does not remove these: it only adds/overwrites files in qc_dir.
    Returns None when there is nothing to flag.
    """
    qc_entry = qc_entry or {}
    changed = (load_manifest(dat_root) or {}).get('profile_data_changed_at')
    ran_at = qc_entry.get('started_at') or qc_entry.get('finished_at')
    if qc_entry.get('status', 'not_run') == 'not_run' or not (changed and ran_at and changed > ran_at):
        changed = None

    def times(d):
        # Matched by the timestamp in the name; main folder only (not subfolders).
        if not os.path.isdir(d):
            return []
        return [m.group(1) for m in map(PROFILE_TS_RE.search, (n for n in os.listdir(d) if n.endswith('.nc'))) if m]

    pdir = os.path.join(nc_root, PROFILE_NC)
    out = set(times(os.path.join(pdir, SUBDIR))) - set(times(pdir))
    leftover = sum(t in out for t in times(qc_dir)) if out else 0
    return {'changed_at': changed, 'leftover': leftover} if changed or leftover else None


def scripts_json(records):
    return [dict(e, first=_fmt(e['first']), last=_fmt(e['last'])) for e in list_scripts(records)]
