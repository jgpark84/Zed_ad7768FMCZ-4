#!/usr/bin/env python3
"""Fetch finalized Control spill files over SSH; keep all originals."""
import argparse
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from control_reconstruct_v1 import SPILL, check_size, collect, common, digest, key, parse_meta, size


def ssh_args(host, cmd):
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
            '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=3', host, cmd]


def ssh(host, cmd):
    return subprocess.check_output(ssh_args(host, cmd))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('recordings', type=Path, help='PC directory containing finalized Control live segments')
    ap.add_argument('--host', default='ad7768')
    ap.add_argument('--remote-dir', default='/root/control_spill')
    ap.add_argument('--run-id')
    ap.add_argument('--session-id', type=int)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    if not a.recordings.is_dir():
        raise ValueError('Recordings directory does not exist')
    local = collect([a.recordings], a.run_id, a.session_id, live_only=True)
    ref = common([m for _, m in local])
    selected = key(ref)
    print(f'Selected run_id={selected[0]}, session_id={selected[1]}', flush=True)
    remote = a.remote_dir.rstrip('/') or '/'
    prefix = f'spill_control_{selected[0]}_{selected[1]}_'
    listing = ssh(a.host, 'find ' + shlex.quote(remote) + ' -maxdepth 1 -type f -name ' + shlex.quote(prefix+'*.bin*') + ' -print')
    paths = set(listing.decode('utf-8').splitlines())
    for path in paths:
        if path.endswith('.bin') and path+'.meta' not in paths:
            raise ValueError(f'Unfinalized remote spill (missing .meta): {path}; stop recording first')
        if path.endswith('.bin.meta.tmp'):
            raise ValueError(f'Unfinalized remote metadata: {path}; stop recording first')
    dest = a.recordings / 'spill'
    matched = fetched = skipped = 0
    metas = [m for _, m in local]
    for path in sorted(paths):
        name = path.rsplit('/', 1)[-1]
        if not SPILL.fullmatch(name):
            continue
        raw = ssh(a.host, 'cat -- ' + shlex.quote(path))
        m = parse_meta(raw, name)
        if key(m) != selected:
            raise ValueError(f'Unexpected remote session: {path}')
        metas.append(m)
        common(metas)
        matched += 1
        print(f'{name}: first={m["first_sample_index"]}, frames={m["num_frames"]}, bytes={size(m)}', flush=True)
        if a.dry_run:
            continue
        dest.mkdir(parents=True, exist_ok=True)
        meta = dest / name
        data = meta.with_suffix('')
        with tempfile.TemporaryDirectory(prefix='.fetch_', dir=dest) as tmp:
            temp = Path(tmp) / data.name
            with temp.open('wb') as f:
                subprocess.run(ssh_args(a.host, 'cat -- ' + shlex.quote(path[:-5])), stdout=f, check=True)
            check_size(temp, m)
            if ssh(a.host, 'cat -- ' + shlex.quote(path)) != raw:
                raise ValueError(f'Remote metadata changed during fetch: {path}')
            if data.exists() and (not data.is_file() or digest(data) != digest(temp)):
                raise ValueError(f'Local data conflict; not overwritten: {data}')
            if meta.exists() and meta.read_bytes() != raw:
                raise ValueError(f'Local metadata conflict; not overwritten: {meta}')
            if data.exists() and meta.exists():
                skipped += 1
                print('  Already present; content verified')
                continue
            if not data.exists():
                temp.replace(data)
            if not meta.exists():
                temp_meta = Path(tmp) / name
                temp_meta.write_bytes(raw)
                temp_meta.replace(meta)
            fetched += 1
            print('  Saved')
    print(f'Matched={matched}, fetched={fetched}, already_present={skipped}')
    if a.dry_run:
        print('Dry run: metadata only; no binary files downloaded.')
    elif matched:
        print(f'Destination: {dest}')
    else:
        print('No finalized spill segments found for this session.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}', file=sys.stderr)
        sys.exit(1)
