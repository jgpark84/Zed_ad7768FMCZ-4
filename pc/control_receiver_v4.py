#!/usr/bin/env python3
"""Independent PC Control recorder for control_recordd_v3 (standard library)."""
import argparse
import json
import os
import re
import select
import shlex
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path
from recording_index_common import write_segment_meta

stopping = False


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def stop_handler(*_):
    global stopping
    stopping = True


def ssh_command(a, op):
    extra = ['--sample-rate-hz', str(a.sample_rate_hz)] if op=='S' and a.sample_rate_hz is not None else []
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
            '-o', 'ServerAliveInterval=3', '-o', 'ServerAliveCountMax=2', a.host,
            shlex.join(['python3', a.remote_client, op, '--mask', f'{a.mask:04x}', '--rec-avg', str(a.rec_avg)]+extra)]


def exact(fd, size):
    data = bytearray()
    while len(data) < size:
        if stopping:
            raise InterruptedError('stop requested')
        if not select.select([fd], [], [], .2)[0]:
            continue
        part = os.read(fd, size-len(data))
        if not part:
            raise EOFError('SSH stream closed')
        data.extend(part)
    return bytes(data)


def packet(fd):
    n, = struct.unpack('<I', exact(fd, 4))
    if not 0 < n <= 4096:
        raise ValueError('invalid packet length')
    return exact(fd, n)


def validate(m, mask, rec_avg):
    if type(m.get('rec_avg')) is not int or m['rec_avg'] != rec_avg:
        raise ValueError('board rec_avg mismatch; update daemon/client')
    if m['schema_version'] != 2 or m['stream_type'] != 'control' or m['channel_mask'] != mask:
        raise ValueError('unexpected recording schema')
    if not re.fullmatch(r'[0-9]+_[0-9]+', m['run_id']):
        raise ValueError('invalid run ID')
    if not isinstance(m['session_id'], int) or not isinstance(m['first_sample_index'], int) or m['first_sample_index'] < 0:
        raise ValueError('invalid indices')
    off = 0
    ids = []
    for ch in m['channels']:
        if ch['offset'] != off:
            raise ValueError('invalid packed offset')
        off += {'<i4':4, '<u4':4, '<u2':2}[ch['dtype']]
        ids.append(ch['id'])
    if ids != [i+4 for i in range(16) if mask & (1<<i)] or off != m['frame_bytes'] or not 0 < off <= 56:
        raise ValueError('invalid packed frame')


class Segment:
    def __init__(self, a, m, first):
        self.meta = dict(m, kind='live', first_sample_index=first, num_frames=0)
        self.path = a.out_dir / f"control_idx_{m['run_id']}_{m['session_id']}_{first:016d}.bin"
        self.file = self.path.open('xb', buffering=0)
        try:
            write_segment_meta('control', self.path, self.meta, True)
        except BaseException:
            self.file.close(); raise
        self.start = time.monotonic()
        log('Opened:', self.path)

    def write(self, data):
        view = memoryview(data)
        while view:
            n = self.file.write(view)
            if not n:
                raise OSError('short disk write')
            view = view[n:]
        self.meta['num_frames'] += len(data)//self.meta['frame_bytes']

    def close(self):
        if self.file.closed:
            return
        try:
            os.fsync(self.file.fileno())
        finally:
            self.file.close()
        if self.path.stat().st_size != self.meta['num_frames']*self.meta['frame_bytes']:
            raise OSError('Incomplete segment; start meta retained')
        write_segment_meta('control', self.path, self.meta)
        log('Closed:', self.path, 'frames=', self.meta['num_frames'])


def terminate(p):
    if p.stdin:
        p.stdin.close()
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait()
    if p.stdout:
        p.stdout.close()


def remote_stop(a):
    try:
        r = subprocess.run(ssh_command(a, 'Q'), capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip() == 'OK stopped':
            log('Board: OK stopped')
            return True
        log('Board stop not confirmed:', r.stdout, r.stderr)
    except (OSError, subprocess.TimeoutExpired) as e:
        log('Board stop not confirmed:', e)
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default='ad7768')
    p.add_argument('--remote-client', default='/root/control_record_client_v3.py')
    p.add_argument('--rec-avg', type=int, default=1)
    p.add_argument('--mask', type=lambda x:int(x,16), default=0xffff)
    p.add_argument('-o','--out-dir', type=Path, default=Path('recordings/control'))
    p.add_argument('--segment-seconds', type=float, default=60)
    p.add_argument('--reconnect-seconds', type=float, default=2)
    p.add_argument('--sample-rate-hz', type=float)
    p.add_argument('--stop-only', action='store_true')
    p.add_argument('--resume-run')
    p.add_argument('--resume-session',type=int)
    a = p.parse_args()
    if not 0<a.mask<=0xffff or a.segment_seconds<=0 or a.reconnect_seconds<0 or (a.sample_rate_hz is not None and a.sample_rate_hz<=0):
        p.error('invalid settings')
    if not 1 <= a.rec_avg <= 1024 or (a.rec_avg > 1 and a.mask & 0x30 and not a.stop_only):
        p.error('rec-avg must be 1..1024; PHASE channels require 1')
    if a.stop_only:
        return 0 if remote_stop(a) else 1
    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    if bool(a.resume_run) != bool(a.resume_session): p.error('resume requires run and session')
    identity = None
    schema = None
    end = 0
    count = 0
    while not stopping:
        op = 'R' if identity or a.resume_run else 'S'
        proc = None
        seg = None
        fatal = False
        try:
            proc = subprocess.Popen(ssh_command(a, op), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0, start_new_session=True)
            raw = packet(proc.stdout.fileno())
            if not raw.startswith(b'{'):
                msg = raw.decode(errors='replace')
                if op == 'R' and 'no matching disconnected recording' in msg:
                    raise ConnectionError(msg)
                raise ValueError(msg)
            m = json.loads(raw)
            validate(m, a.mask, a.rec_avg)
            key = (m['run_id'], m['session_id'], m['start_timestamp_ns'])
            layout = (m['frame_bytes'], m['channels'], m['rec_avg'])
            if identity is not None and (key != identity or layout != schema or m['first_sample_index'] < end):
                raise ValueError('session, schema or sample index changed')
            if a.resume_run and key[:2]!=(a.resume_run,a.resume_session): raise ValueError('Resume identity mismatch')
            identity, schema = key, layout
            if a.sample_rate_hz is not None and m['sample_rate_hz']!=a.sample_rate_hz:
                raise ValueError('Board sample rate mismatch')
            end = m['first_sample_index']
            log('Connected:', key, 'first=', end, 'stride=', m['frame_bytes'], 'rec_avg=', m['rec_avg'])
            while not stopping:
                data = packet(proc.stdout.fileno())
                stride = m['frame_bytes']
                if len(data)%stride or len(data)>32*stride:
                    raise ValueError('invalid data packet')
                if seg is None:
                    seg = Segment(a,m,end)
                seg.write(data)
                end += len(data)//stride
                count += len(data)//stride
                proc.stdin.write(f'A {end}\n'.encode('ascii'))
                if time.monotonic()-seg.start >= a.segment_seconds:
                    seg.close(); seg=None
        except InterruptedError:
            pass
        except (EOFError, ConnectionError, BrokenPipeError) as e:
            log('Disconnected:', e)
            if identity is None:
                log('Initial start not confirmed; check board before restarting.')
                fatal=True
        except (OSError, ValueError, KeyError, TypeError) as e:
            log('Recording error:', e)
            fatal=True
        finally:
            if proc is not None:
                try:
                    terminate(proc)
                except OSError as e:
                    log('SSH cleanup:', e)
            if seg is not None:
                try:
                    seg.close()
                except OSError as e:
                    log('Segment finalization error:', e)
                    fatal=True
        if fatal:
            log('Board may still be recording; use --stop-only if needed.')
            return 1
        if not stopping:
            log('Reconnecting same session...')
            deadline=time.monotonic()+a.reconnect_seconds
            while not stopping and time.monotonic()<deadline:
                time.sleep(.1)
    if identity is not None and not remote_stop(a):
        log('Board may still be spilling. Retry --stop-only after reconnect.')
        return 1
    log('Stopped. PC frames=',count)
    return 0


if __name__=='__main__':
    sys.exit(main())
