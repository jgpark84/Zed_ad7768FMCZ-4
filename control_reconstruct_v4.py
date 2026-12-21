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


if __name__ == '__main__':
    from recording_recovery import reconstruct_main
    reconstruct_main('control')
