"""Session metadata + indexed segment filenames. No periodic metadata writes."""
import json
import math
import errno
import os
import re
import tempfile
from pathlib import Path

RUN = {'adc': r'[0-9]{8}_[0-9]{6}_[0-9]+', 'control': r'[0-9]+_[0-9]+'}
PREFIX = {'adc': r'(?P<prefix>.+)_idx_', 'control': r'(?P<prefix>control|spill_control)_idx_'}


def session_name(stream, run, sid):
    if not re.fullmatch(RUN[stream], run) or type(sid) is not int or sid <= 0:
        raise ValueError('Invalid session identity')
    return f'{stream}_session_{run}_{sid}.meta'


def indexed_name(stream, name):
    m = re.fullmatch(PREFIX[stream] + '(' + RUN[stream] + r')_([0-9]+)_([0-9]+)(?:_p[0-9]+)?\.bin', name)
    if not m:
        return None
    prefix, run, sid, first = m.groups()
    if int(sid) <= 0:
        raise ValueError('Invalid session ID')
    return run, int(sid), int(first), 'spill' if prefix in ('spill', 'spill_control') else 'live'


def key(m):
    return m['run_id'], m['session_id']


def session_bytes(stream, m):
    if stream == 'adc':
        return ''.join(f'{k}={m[k]}\n' for k in ('run_id', 'session_id', 'rec_avg', 'frame_bytes')).encode()
    return (json.dumps(m, indent=2, allow_nan=False)+'\n').encode()


def read_session(stream, raw, name):
    if stream == 'adc':
        m = dict(x.split('=',1) for x in raw.decode().splitlines() if x.strip())
        for k in ('session_id','rec_avg','frame_bytes'):
            m[k] = int(m[k])
        if m['frame_bytes'] != 16 or m['rec_avg'] <= 0:
            raise ValueError('Invalid ADC session format')
    else:
        m = json.loads(raw)
        if m.get('kind') != 'session' or m.get('first_sample_index') != 0 or m.get('num_frames') != 0:
            raise ValueError('Invalid Control session metadata')
    if name != session_name(stream,*key(m)):
        raise ValueError(f'Session filename/identity mismatch: {name}')
    return m


def compatible(stream, a, b):
    fields = ('run_id','session_id','rec_avg','frame_bytes')
    if stream == 'control':
        fields += ('schema_version','stream_type','start_timestamp_ns','channel_mask','channels')
    if any(a[k] != b[k] for k in fields):
        raise ValueError('Conflicting session metadata')
    if a.get('sample_rate_hz') is not None and b.get('sample_rate_hz') is not None and a['sample_rate_hz'] != b['sample_rate_hz']:
        raise ValueError('Conflicting sample rates')


def publish_bytes(path, raw):
    # Atomic publication, no overwrite. Same-directory temp survives only on crash.
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.'+path.name+'.', suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        if path.exists():
            raise FileExistsError(path)
        # One writer per stream/session/location is required, as in existing recorder.
        os.replace(tmp,path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                os.fsync(dfd)
            except OSError as e:
                if e.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
                print(f"WARNING: directory fsync not supported: {path.parent}")
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_session(directory, stream, m):
    path = Path(directory)/session_name(stream,*key(m))
    if path.exists():
        compatible(stream,read_session(stream,path.read_bytes(),path.name),m)
        return path
    publish_bytes(path,session_bytes(stream,m))
    return path


def segment_count(path, stride):
    n, remainder = divmod(path.stat().st_size,stride)
    if remainder:
        # Preserve originals; only complete frames are eligible for reconstruction.
        print(f'WARNING: {path}: ignoring {remainder} incomplete trailing bytes')
    return n


def indexed_meta(stream, path, sessions):
    run,sid,first,kind = indexed_name(stream,path.name)
    if (run,sid) not in sessions:
        raise ValueError(f'Missing session metadata for {path}')
    m = dict(sessions[run,sid],first_sample_index=first,kind=kind)
    m['num_frames'] = segment_count(path,m['frame_bytes'])
    m['discarded_trailing_bytes']=path.stat().st_size%m['frame_bytes']
    return m


def scan_indexed(stream, roots, run_id=None, session_id=None, live_only=False):
    dirs=set(); files=set()
    for r in map(Path,roots):
        if r.is_dir():
            dirs.add(r.resolve())
            if not live_only and (r/'spill').is_dir(): dirs.add((r/'spill').resolve())
        elif r.is_file():
            dirs.add(r.resolve().parent)
            if r.suffix == '.bin': files.add(r.resolve())
        else: raise FileNotFoundError(r)
    sessions={}
    for d in sorted(dirs):
        for p in sorted(d.glob(f'{stream}_session_*.meta')):
            m=read_session(stream,p.read_bytes(),p.name)
            k=key(m)
            if run_id is not None and k[0]!=run_id or session_id is not None and k[1]!=session_id: continue
            if k in sessions:
                compatible(stream,sessions[k],m)
                if stream=='control' and sessions[k].get('sample_rate_hz') is None:
                    sessions[k]['sample_rate_hz']=m.get('sample_rate_hz')
            else: sessions[k]=m
    for r in map(Path,roots):
        if r.is_dir():
            files.update(p.resolve() for p in r.glob('*.bin'))
            if not live_only: files.update(p.resolve() for p in (r/'spill').glob('*.bin'))
    result=[]
    for p in sorted(files):
        info=indexed_name(stream,p.name)
        if not info: continue
        run,sid,first,kind=info
        if live_only and kind!='live' or run_id is not None and run!=run_id or session_id is not None and sid!=session_id: continue
        start=Path(str(p)+'.start.meta');end=Path(str(p)+'.meta')
        if start.exists() or end.exists():
            sm=read_segment_meta(stream,start.read_bytes(),p.name,True) if start.exists() else None
            em=read_segment_meta(stream,end.read_bytes(),p.name) if end.exists() else None
            if sm is not None and em is not None: compatible(stream,sm,em)
            m=dict(em or sm)
            if sm and em and m.get('sample_rate_hz') is None:m['sample_rate_hz']=sm.get('sample_rate_hz')
            n=segment_count(p,m['frame_bytes'])
            if em is not None and (em['num_frames']!=n or p.stat().st_size!=n*m['frame_bytes']):
                raise ValueError(f'Closed metadata/file mismatch: {p}')
            m['num_frames']=n
            m['discarded_trailing_bytes']=p.stat().st_size%m['frame_bytes']
            result.append((p,m))
        else: result.append((p,indexed_meta(stream,p,sessions)))
    return result


def write_segment_meta(stream, path, m, initial=False):
    m=dict(m)
    if initial: m.pop('num_frames',None)
    if stream=='adc':
        raw=''.join(f'{k}={v}\n' for k,v in m.items() if k!='kind' and v is not None).encode()
    else: raw=(json.dumps(m,indent=2,allow_nan=False)+'\n').encode()
    publish_bytes(str(path)+('.start.meta' if initial else '.meta'),raw)


def read_segment_meta(stream, raw, name, initial=False):
    if stream=='control':
        m=json.loads(raw)
    else:
        m=dict(x.split('=',1) for x in raw.decode().splitlines() if x.strip())
        for k in ('session_id','first_sample_index','num_frames','rec_avg','frame_bytes','start_timestamp_ns','channel_count','channel_mask'):
            if k in m:m[k]=int(m[k])
        if 'sample_rate_hz' in m:m['sample_rate_hz']=float(m['sample_rate_hz'])
    run,sid,first,kind=indexed_name(stream,name)
    if key(m)!=(run,sid) or m['first_sample_index']!=first or m.get('kind',kind)!=kind:
        raise ValueError(f'Filename/metadata mismatch: {name}')
    m['kind']=kind
    if initial and 'num_frames' in m:raise ValueError(f'Unexpected start frame count: {name}')
    if type(m['frame_bytes']) is not int or not 0<m['frame_bytes']<=56:raise ValueError('Invalid frame size')
    if stream=='adc' and (m['frame_bytes']!=16 or m['rec_avg']<=0):raise ValueError('Invalid ADC format')
    rate=m.get('sample_rate_hz')
    if rate is not None and (type(rate) not in (int,float) or not math.isfinite(rate) or rate<=0):raise ValueError('Invalid sample rate')
    return m
