#!/usr/bin/env python3
"""Strict reconstruction of Control schema-v2 live/spill segments (Python 3)."""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

LIVE = re.compile(r'control_([0-9]+_[0-9]+)_([0-9]+)_([0-9]+)\.bin\.meta')
SPILL = re.compile(r'spill_control_([0-9]+_[0-9]+)_([0-9]+)_([0-9]+)\.bin\.meta')
NAMES = ['AVG%d' % i for i in range(4)] + ['PHASE0', 'PHASE1'] + [
    'AO%d' % i for i in range(6)] + ['PID%d' % i for i in range(4)]
CHUNK = 1024 * 1024


def layout(mask):
    channels = []
    offset = 0
    for i, name in enumerate(NAMES):
        if not mask & (1 << i):
            continue
        dtype, width, bits = ('<u2', 2, 16) if 6 <= i < 10 else (
            ('<u4', 4, 20) if 10 <= i < 12 else ('<i4', 4, 32))
        channels.append(dict(id=i+4, name=name, dtype=dtype, offset=offset, valid_bits=bits))
        offset += width
    return channels, offset


def parse_meta(raw, name):
    match = LIVE.fullmatch(name) or SPILL.fullmatch(name)
    if match is None:
        raise ValueError(f'Not a Control segment name: {name}')
    m = json.loads(raw)
    if not isinstance(m, dict):
        raise ValueError(f'{name}: metadata must be an object')
    for field in ('schema_version', 'session_id', 'start_timestamp_ns', 'first_sample_index',
                  'num_frames', 'frame_bytes', 'channel_mask'):
        if type(m.get(field)) is not int or m[field] < 0:
            raise ValueError(f'{name}: invalid {field}')
    kind = 'spill' if SPILL.fullmatch(name) else 'live'
    if (m['schema_version'] != 2 or m.get('stream_type') != 'control' or
            m.get('kind') != kind or m.get('run_id') != match[1] or
            m['session_id'] != int(match[2]) or m['session_id'] == 0 or
            m['start_timestamp_ns'] == 0):
        raise ValueError(f'{name}: invalid schema or identity')
    if kind == 'live' and m['first_sample_index'] != int(match[3]):
        raise ValueError(f'{name}: filename/index mismatch')
    if not 0 < m['channel_mask'] <= 0xffff:
        raise ValueError(f'{name}: invalid mask')
    channels, stride = layout(m['channel_mask'])
    if m.get('channels') != channels or m['frame_bytes'] != stride:
        raise ValueError(f'{name}: channel layout/stride mismatch')
    if 'sample_rate_hz' not in m:
        raise ValueError(f'{name}: missing sample_rate_hz')
    rate = m['sample_rate_hz']
    if rate is not None and (type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0):
        raise ValueError(f'{name}: invalid sample_rate_hz')
    m['rec_avg'] = m.get('rec_avg', 1)
    if type(m['rec_avg']) is not int or not 1 <= m['rec_avg'] <= 1024 or (m['rec_avg'] > 1 and m['channel_mask'] & 0x30):
        raise ValueError(f'{name}: invalid rec_avg')
    return m


def key(m):
    return m['run_id'], m['session_id']


def size(m):
    return m['num_frames'] * m['frame_bytes']


def check_size(path, m):
    actual = path.stat().st_size
    if not path.is_file() or actual != size(m):
        raise ValueError(f'{path}: size mismatch: actual={actual}, expected={size(m)}')


def common(metas):
    ref = metas[0]
    fields = ('run_id', 'session_id', 'start_timestamp_ns', 'channel_mask', 'frame_bytes', 'channels', 'rec_avg')
    for m in metas:
        if any(m[k] != ref[k] for k in fields):
            raise ValueError('Mixed session identity, channel layout or rec_avg')
    rates = {m['sample_rate_hz'] for m in metas if m['sample_rate_hz'] is not None}
    if len(rates) > 1:
        raise ValueError('Conflicting sample_rate_hz values')
    return dict(ref, sample_rate_hz=next(iter(rates), None))


def collect(roots, run_id=None, session_id=None, live_only=False):
    candidates = set()
    for root in roots:
        if root.is_file():
            candidates.add(root.resolve())
        elif root.is_dir():
            candidates.update(p.resolve() for p in root.glob('control_*.bin.meta'))
            if not live_only:
                candidates.update(p.resolve() for p in root.glob('spill_control_*.bin.meta'))
                candidates.update(p.resolve() for p in (root / 'spill').glob('spill_control_*.bin.meta'))
        else:
            raise ValueError(f'Input not found: {root}')
    segments = []
    for p in sorted(candidates):
        match = LIVE.fullmatch(p.name) or (None if live_only else SPILL.fullmatch(p.name))
        if not match:
            raise ValueError(f'Unexpected metadata filename: {p}')
        if (run_id is not None and match[1] != run_id) or (session_id is not None and int(match[2]) != session_id):
            continue
        m = parse_meta(p.read_bytes(), p.name)
        segments.append((p.with_suffix(''), m))
    if not segments:
        raise ValueError('No matching Control segments')
    keys = {key(m) for _, m in segments}
    if len(keys) != 1:
        choices = '\n'.join(f'  --run-id {r} --session-id {s}' for r, s in sorted(keys))
        raise ValueError('Multiple sessions; select one:\n' + choices)
    for p, m in segments:
        check_size(p, m)
    common([m for _, m in segments])
    # Detect unfinished/unpaired binary files for the selected session.
    run, session = next(iter(keys))
    directories = {p.parent for p, _ in segments}
    for root in roots:
        if root.is_dir():
            directories.add(root.resolve())
            if not live_only and (root / 'spill').is_dir():
                directories.add((root / 'spill').resolve())
    for directory in directories:
        patterns = [f'control_{run}_{session}_*.bin']
        if not live_only:
            patterns.append(f'spill_control_{run}_{session}_*.bin')
        for pattern in patterns:
            for p in directory.glob(pattern):
                if not Path(str(p)+'.meta').is_file():
                    raise ValueError(f'Unfinalized segment (missing .meta): {p}')
    return segments


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(CHUNK), b''):
            h.update(chunk)
    return h.hexdigest()


def reconstruct(segments, output, expected_end=None, verify_only=False):
    ref = common([m for _, m in segments])
    ordered = sorted(segments, key=lambda item: (item[1]['first_sample_index'], str(item[0])))
    cursor = 0
    gaps = overlaps = 0
    plan = []
    print(f'Selected run_id={ref["run_id"]}, session_id={ref["session_id"]}')
    print(f'Mask=0x{ref["channel_mask"]:04X}, frame_bytes={ref["frame_bytes"]}')
    for p, m in ordered:
        start = m['first_sample_index']
        end = start + m['num_frames']
        print(f'  [{start}, {end}) {m["num_frames"]:>9} frames {m["kind"]:5} {p.name}')
        if start == end:
            print('    Empty segment; ignored')
            continue
        if start > cursor:
            gaps += start - cursor
            print(f'    GAP [{cursor}, {start})')
        elif start < cursor:
            overlaps += min(cursor, end) - start
            print(f'    OVERLAP [{start}, {min(cursor, end)})')
        cursor = max(cursor, end)
        plan.append((p, m))
    if not plan:
        raise ValueError('No nonempty segments')
    if expected_end is not None:
        if expected_end < cursor:
            raise ValueError(f'Observed end {cursor} exceeds expected end {expected_end}')
        if expected_end > cursor:
            gaps += expected_end - cursor
            print(f'    TRAILING GAP [{cursor}, {expected_end})')
    print(f'Gaps={gaps}, overlaps={overlaps}, observed_end={cursor}')
    if gaps or overlaps:
        raise ValueError('Strict continuity check failed; no reconstructed file written')
    expected_size = cursor * ref['frame_bytes']
    print(f'Frames={cursor}, bytes={expected_size}')
    if expected_end is None:
        print('NOTE: final board sample count not supplied; trailing loss cannot be ruled out.')
    if verify_only:
        print('Verification passed (metadata and file sizes; no output written).')
        return
    meta_out = Path(str(output) + '.meta')
    if output.exists() or meta_out.exists():
        raise ValueError(f'Output already exists; choose another filename: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    # Use a temporary directory on the output filesystem; publish only validated data.
    with tempfile.TemporaryDirectory(prefix='.control_reconstruct_', dir=output.parent) as tmp:
        temp = Path(tmp) / 'data.bin'
        temp_meta = Path(tmp) / 'data.bin.meta'
        h = hashlib.sha256()
        with temp.open('wb') as out:
            for p, m in plan:
                check_size(p, m)
                remaining = size(m)
                with p.open('rb') as src:
                    while remaining:
                        chunk = src.read(min(CHUNK, remaining))
                        if not chunk:
                            raise ValueError(f'Unexpected EOF: {p}')
                        out.write(chunk)
                        h.update(chunk)
                        remaining -= len(chunk)
                    if src.read(1):
                        raise ValueError(f'Input grew during reconstruction: {p}')
            out.flush()
            os.fsync(out.fileno())
        if temp.stat().st_size != expected_size:
            raise ValueError('Reconstructed size mismatch')
        result = dict(ref, kind='reconstructed', first_sample_index=0, num_frames=cursor,
                      sha256=h.hexdigest(), gap_frames=0, overlap_frames=0,
                      expected_end_index=expected_end,
                      segments=[dict(file=p.name, kind=m['kind'], first_sample_index=m['first_sample_index'],
                                     num_frames=m['num_frames']) for p, m in plan])
        with temp_meta.open('w', encoding='utf-8') as f:
            json.dump(result, f, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        if output.exists() or meta_out.exists():
            raise ValueError('Output appeared during reconstruction; not overwritten')
        temp.replace(output)
        temp_meta.replace(meta_out)
    print(f'Saved: {output}\nMetadata: {meta_out}\nSHA256: {h.hexdigest()}')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('inputs', nargs='+', type=Path, help='Recording directories or segment .bin.meta files; spill/ is searched automatically')
    ap.add_argument('-o', '--output', type=Path)
    ap.add_argument('--run-id')
    ap.add_argument('--session-id', type=int)
    ap.add_argument('--strict', action='store_true', help='Compatibility flag; strict validation is always enabled')
    ap.add_argument('--expected-end', type=int, help='Final exclusive sample index reported by board after stop')
    ap.add_argument('--verify-only', action='store_true')
    a = ap.parse_args()
    if not a.verify_only and a.output is None:
        ap.error('-o/--output is required unless --verify-only is used')
    if a.expected_end is not None and a.expected_end < 0:
        ap.error('--expected-end must be nonnegative')
    segments = collect(a.inputs, a.run_id, a.session_id)
    reconstruct(segments, a.output, a.expected_end, a.verify_only)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError) as e:
        print(f'ERROR: {e}', file=sys.stderr)
        sys.exit(1)
