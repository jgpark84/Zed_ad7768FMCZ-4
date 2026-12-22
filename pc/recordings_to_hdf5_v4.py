#!/usr/bin/env python3
"""Convert strictly reconstructed ADC and Control recordings to one HDF5 file.
Optional GUI recording-start settings JSON; no resampling or clock alignment.
Dependencies: numpy, h5py.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import h5py
import numpy as np

CHUNK = 65536
MAX_U64 = (1 << 64) - 1


def integer(m, key, minimum=0):
    v = m[key]
    if type(v) is not int or v < minimum or v > MAX_U64:
        raise ValueError(f'Invalid {key}: {v!r}')
    return v


def read_source(path, stream):
    meta_path = Path(str(path) + '.meta')
    raw = meta_path.read_text(encoding='utf-8')
    if stream == 'ADC':
        m = {}
        for line in raw.splitlines():
            if not line.strip():
                continue
            k, v = (x.strip() for x in line.split('=', 1))
            if k in m:
                raise ValueError(f'Duplicate ADC metadata key: {k}')
            m[k] = v if k == 'run_id' else float(v) if k == 'sample_rate_hz' else int(v)
        if (integer(m, 'gap_count') or integer(m, 'overlap_count') or
                integer(m, 'span_frames') != integer(m, 'num_frames')):
            raise ValueError('ADC reconstruction contains gaps/overlaps or inconsistent span')
        if integer(m, 'frame_bytes') != 16:
            raise ValueError('ADC frame must be 16 bytes')
        integer(m, 'rec_avg', 1)
        channels = [dict(id=i, name=f'AI{i}', dtype='<i4', offset=i*4,
                         valid_bits=24) for i in range(4)]
    else:
        m = json.loads(raw)
        if (m.get('schema_version') != 2 or m.get('stream_type') != 'control' or
                m.get('kind') != 'reconstructed' or integer(m, 'gap_frames') or
                integer(m, 'overlap_frames')):
            raise ValueError('Control input must be a gap-free schema-v2 reconstruction')
        if integer(m, 'first_sample_index') != 0:
            raise ValueError('Control reconstruction must start at index 0')
        mask = integer(m, 'channel_mask', 1)
        m['rec_avg'] = m.get('rec_avg', 1)
        if integer(m, 'rec_avg', 1) > 1024 or (m['rec_avg'] > 1 and mask & 0x30):
            raise ValueError('Invalid Control rec_avg')
        if mask > 0xffff:
            raise ValueError('Invalid Control mask')
        names = [f'AVG{i}' for i in range(4)] + ['PHASE0', 'PHASE1'] + [f'AO{i}' for i in range(6)] + [f'PID{i}' for i in range(4)]
        channels, offset = [], 0
        for i, name in enumerate(names):
            if mask & (1 << i):
                dt, bits = ('<u2',16) if 6 <= i < 10 else ('<u4',20) if 10 <= i < 12 else ('<i4',32)
                channels.append(dict(id=i+4, name=name, dtype=dt, offset=offset, valid_bits=bits))
                offset += np.dtype(dt).itemsize
        if channels != m.get('channels') or offset != integer(m, 'frame_bytes'):
            raise ValueError('Control channel layout does not match mask')
        integer(m, 'start_timestamp_ns', 1)
        if m.get('expected_end_index') is not None and m['expected_end_index'] != m['num_frames']:
            raise ValueError('Control expected end mismatch')
        sha = m.get('sha256')
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('Missing or invalid Control SHA-256')
    first, n, stride = integer(m, 'first_sample_index'), integer(m, 'num_frames', 1), integer(m, 'frame_bytes', 1)
    if first + n > MAX_U64:
        raise ValueError('Sample index range exceeds uint64')
    integer(m, 'session_id', 1)
    if not isinstance(m.get('run_id'), str) or not m['run_id']:
        raise ValueError('Invalid run_id')
    if path.stat().st_size != n * stride:
        raise ValueError(f'{path}: file size does not match metadata')
    dtype = np.dtype(dict(names=[c['name'] for c in channels], formats=[c['dtype'] for c in channels],
                          offsets=[c['offset'] for c in channels], itemsize=stride))
    return dict(path=path, raw=raw, meta=m, channels=channels, dtype=dtype, first=first, n=n, stride=stride)


def positive_rate(v):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int,float)) or not math.isfinite(v) or v <= 0:
        raise ValueError('Sample rate must be a positive finite number')
    return float(v)


def write_group(h5, name, src, rate, rate_source, compression):
    g = h5.create_group(name)
    m, n, first, stride = src['meta'], src['n'], src['first'], src['stride']
    for k in ('run_id', 'session_id', 'first_sample_index', 'num_frames', 'frame_bytes', 'rec_avg', 'channel_mask', 'start_timestamp_ns'):
        if k in m:
            g.attrs[k] = m[k] if isinstance(m[k],str) else np.uint64(m[k])
    g.attrs['source_file'] = src['path'].name
    g.attrs['index_end_exclusive'] = np.uint64(first+n)
    g.attrs['sample_rate_known'] = rate is not None
    g.attrs['sample_rate_source'] = rate_source
    if rate is not None:
        g.attrs['sample_rate_hz'] = rate
    g.attrs['time_reference'] = 'first stored frame; independent stream, not synchronized'
    g.attrs['start_timestamp_known'] = 'start_timestamp_ns' in m
    if 'start_timestamp_ns' in m:
        g.attrs['start_timestamp_source'] = 'original Control metadata; not a verified hardware sample timestamp'
    g.create_dataset('source_metadata', data=src['raw'], dtype=h5py.string_dtype('utf-8'))
    opts = dict(chunks=(min(n, CHUNK),), fletcher32=True)
    if compression == 'gzip':
        opts.update(compression='gzip', compression_opts=1, shuffle=True)
    idx = g.create_dataset('sample_index', (n,), dtype='<u8', **opts)
    idx.make_scale('sample_index')
    datasets = {}
    for c in src['channels']:
        ds = g.create_dataset(c['name'], (n,), dtype=c['dtype'], **opts)
        ds.attrs['channel_id'] = c['id']
        ds.attrs['valid_bits'] = c['valid_bits']
        ds.attrs['source_offset_bytes'] = c['offset']
        ds.attrs['units'] = 'counts/code' if not c['name'].startswith('PHASE') else 'BAM32 code'
        ds.dims[0].attach_scale(idx)
        datasets[c['name']] = ds
    time = None
    if rate is not None:
        time = g.create_dataset('time_s', (n,), dtype='<f8', **opts)
        time.attrs['units'] = 's'
        time.attrs['reference'] = 'first stored frame (not common time origin)'
        time.dims[0].attach_scale(idx)
    digest = hashlib.sha256()
    with src['path'].open('rb') as f:
        for start in range(0, n, CHUNK):
            end = min(n, start + CHUNK)
            buf = f.read((end-start)*stride)
            if len(buf) != (end-start)*stride:
                raise ValueError(f'{name}: short read')
            digest.update(buf)
            arr = np.frombuffer(buf, dtype=src['dtype'])
            idx[start:end] = np.arange(start, end, dtype=np.uint64) + np.uint64(first)
            for channel, ds in datasets.items():
                ds[start:end] = arr[channel]
            if time is not None:
                time[start:end] = np.arange(start, end, dtype=np.float64)/rate
        if f.read(1):
            raise ValueError(f'{name}: input grew during conversion')
    sha = digest.hexdigest()
    if m.get('sha256') and sha != m['sha256']:
        raise ValueError(f'{name}: source SHA-256 mismatch')
    g.attrs['source_sha256'] = sha
    g.attrs['source_sha256_verified_against_metadata'] = 'sha256' in m
    print(f'{name}: frames={n}, channels={len(datasets)}, index=[{first}, {first+n}), sample_rate_hz={rate}', flush=True)


def read_settings(path, stream, src):
    if path is None:
        return None
    raw = path.read_text(encoding='utf-8')
    def reject_constant(value):
        raise ValueError(f'Invalid JSON constant: {value}')
    m = json.loads(raw, parse_constant=reject_constant)
    if (not isinstance(m, dict) or m.get('schema_version') != 1 or
            m.get('kind') != 'recording_start_settings' or m.get('stream') != stream):
        raise ValueError(f'{path}: invalid {stream} settings JSON')
    key = 'rec_avg' if stream == 'ADC' else 'channel_mask'
    if not isinstance(m.get('recording'), dict) or integer(m['recording'], key, 1) != src['meta'][key]:
        raise ValueError(f'{path}: {key} differs from recording metadata')
    if stream == 'Control' and (type(m['recording'].get('rec_avg', 1)) is not int or m['recording'].get('rec_avg', 1) != src['meta']['rec_avg']):
        raise ValueError(f'{path}: Control rec_avg differs from recording metadata')
    if not isinstance(m.get('recording_token'), str) or not m['recording_token']:
        raise ValueError(f'{path}: missing recording token')
    for k in ('ai_offset_v', 'ai_offset_counts'):
        vals = m.get(k)
        if vals is not None:
            if not isinstance(vals, list) or len(vals) != 4:
                raise ValueError(f'{path}: invalid {k}')
            for v in vals:
                if k == 'ai_offset_counts':
                    if type(v) is not int or not -(1<<31) <= v < (1<<31):
                        raise ValueError(f'{path}: invalid signed32 offset')
                elif type(v) not in (int, float) or not math.isfinite(v):
                    raise ValueError(f'{path}: invalid offset voltage')
    positive_rate(m.get('ai_vref_v'))
    return path, raw, m


def write_settings(h5, name, settings):
    stream = h5[name]
    stream.attrs['recording_settings_present'] = settings is not None
    if settings is None:
        return
    path, raw, m = settings
    g = h5.require_group('Settings').create_group(name)
    g.attrs['source_file'] = path.name
    g.attrs['pairing'] = 'user-selected snapshot; rec_avg and applicable mask checked, session identity not independently verified'
    g.attrs['recording_token'] = m['recording_token']
    g.attrs['source_json_sha256'] = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    g.create_dataset('source_json', data=raw, dtype=h5py.string_dtype('utf-8'))
    for key in ('ai_vref_v', 'display_ai_vref_v', 'main_avg', 'captured_at_utc',
                'last_apply_utc', 'settings_status', 'hardware_readback_verified',
                'adc_offset_corrected', 'control_avg_offset_corrected'):
        if m.get(key) is not None:
            g.attrs[key] = m[key]
    for key, dtype in [('ai_offset_v', '<f8'), ('ai_offset_counts', '<i4')]:
        if m.get(key) is not None:
            g.create_dataset(key, data=np.asarray(m[key], dtype=dtype))
    for key in ('pid0', 'cordic', 'ao', 'register_values_u32', 'recording'):
        if key in m:
            g.create_dataset(key + '_json', data=json.dumps(m[key], ensure_ascii=False, allow_nan=False),
                             dtype=h5py.string_dtype('utf-8'))
    stream.attrs['recording_settings_path'] = g.name
    print(f'{name}: settings included from {path}', flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--adc', type=Path, help='Strictly reconstructed ADC .bin')
    p.add_argument('--control', type=Path, help='Strictly reconstructed Control .bin')
    p.add_argument('-o', '--output', required=True, type=Path)
    p.add_argument('--adc-settings', type=Path, help='ADC GUI start settings JSON (optional)')
    p.add_argument('--control-settings', type=Path, help='Control GUI start settings JSON (optional)')
    r = p.add_mutually_exclusive_group()
    r.add_argument('--adc-rate-hz', type=float, help='ADC recording output rate after REC_avg')
    r.add_argument('--adc-input-rate-hz', type=float, help='ADC input frame rate before REC_avg')
    p.add_argument('--control-rate-hz', type=float, help='Control recording frame rate')
    p.add_argument('--compression', choices=['none','gzip'], default='none')
    a = p.parse_args()
    if not (a.adc or a.control):p.error('Provide --adc and/or --control')
    adc = read_source(a.adc, 'ADC') if a.adc else None
    ctrl = read_source(a.control, 'Control') if a.control else None
    adc_settings = read_settings(a.adc_settings, 'ADC', adc) if adc else None
    ctrl_settings = read_settings(a.control_settings, 'Control', ctrl) if ctrl else None
    adc_rate = positive_rate(a.adc_rate_hz)
    adc_source = 'user-provided recording rate' if adc_rate is not None else 'unknown'
    if a.adc_input_rate_hz is not None:
        adc_rate = positive_rate(a.adc_input_rate_hz) / adc['meta']['rec_avg']
        adc_source = 'user-provided input frame rate / rec_avg'
    if adc and adc['meta'].get('sample_rate_hz') is not None:
        ar=positive_rate(adc['meta']['sample_rate_hz'])
        if adc_rate is not None and not math.isclose(ar,adc_rate,rel_tol=1e-12):raise ValueError('ADC rate conflicts with metadata')
        adc_rate=ar;adc_source='source metadata'
    cr = positive_rate(ctrl['meta'].get('sample_rate_hz')) if ctrl else None
    override = positive_rate(a.control_rate_hz)
    if cr is not None and override is not None and not math.isclose(cr, override, rel_tol=1e-12):
        raise ValueError('Control rate conflicts with source metadata')
    control_rate = cr if cr is not None else override
    control_source = 'source metadata' if cr is not None else 'user-provided recording rate' if override is not None else 'unknown'
    a.output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with h5py.File(a.output, 'x') as h5:
            created = True
            h5.attrs['schema_version'] = 1
            h5.attrs['complete'] = False
            h5.attrs['streams_synchronized'] = False
            h5.attrs['pairing'] = 'user-selected inputs; same experiment not independently verified'
            if adc:
                write_group(h5, 'ADC', adc, adc_rate, adc_source, a.compression)
                if a.adc_input_rate_hz is not None:h5['ADC'].attrs['input_frame_rate_hz'] = a.adc_input_rate_hz
                write_settings(h5, 'ADC', adc_settings)
            if ctrl:
                write_group(h5, 'Control', ctrl, control_rate, control_source, a.compression)
                write_settings(h5, 'Control', ctrl_settings)
            h5.attrs['complete'] = True
            h5.flush()
    except BaseException:
        if created:
            a.output.unlink(missing_ok=True)
        raise
    print(f'Saved: {a.output} ({a.output.stat().st_size} bytes)')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as e:
        print(f'ERROR: {e}', file=sys.stderr)
        sys.exit(1)
