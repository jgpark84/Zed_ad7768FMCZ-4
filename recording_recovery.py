"""Manual collection/reconstruction; supports session-index and legacy segments."""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from recording_index_common import (indexed_name, scan_indexed, session_name, read_session,
                                    compatible, key, publish_bytes, segment_count, read_segment_meta)

CHUNK = 1024 * 1024
ADC_LEGACY = re.compile(r'(?:record|spill)_[0-9]{8}_[0-9]{6}_[0-9]+\.bin')
CONTROL_LEGACY = re.compile(r'(?:control|spill_control)_([0-9]+_[0-9]+)_([0-9]+)_([0-9]+)\.bin')


def selected(m, run, sid):
    return (run is None or m['run_id']==run) and (sid is None or m['session_id']==sid)


def legacy_meta(stream, raw, name):
    if stream == 'control':
        from control_reconstruct_v4 import parse_meta
        return parse_meta(raw,name+'.meta')
    m = dict(x.split('=',1) for x in raw.decode().splitlines() if '=' in x)
    for k in ('session_id','first_sample_index','num_frames','rec_avg','frame_bytes'):
        m[k]=int(m[k])
    session_name('adc',*key(m))
    if m['frame_bytes']!=16 or m['rec_avg']<=0 or min(m['first_sample_index'],m['num_frames'])<0:
        raise ValueError(f'Invalid ADC metadata: {name}')
    if 'sample_rate_hz' in m:m['sample_rate_hz']=float(m['sample_rate_hz'])
    m['kind']='spill' if name.startswith('spill_') else 'live'
    return m


def validate_control(m, name):
    from control_reconstruct_v4 import parse_meta
    # Reuse the original wire/layout validator, with a synthetic legacy filename.
    prefix='spill_control' if m['kind']=='spill' else 'control'
    parse_meta(json.dumps(m),f'{prefix}_{m["run_id"]}_{m["session_id"]}_{m["first_sample_index"]}.bin.meta')


def legacy_match(stream,name):
    return (ADC_LEGACY if stream=='adc' else CONTROL_LEGACY).fullmatch(name)


def collect(stream, roots, run=None, sid=None, live_only=False):
    roots=list(map(Path,roots)); normalized=[]
    for r in roots:
        normalized.append(r.with_suffix('') if r.is_file() and r.name.endswith('.bin.meta') else r)
    result=scan_indexed(stream,normalized,run,sid,live_only)
    files=set()
    for r in normalized:
        if r.is_dir():
            files.update(r.glob('*.bin'))
            if not live_only: files.update((r/'spill').glob('*.bin'))
        elif r.is_file(): files.add(r)
    missing=[]
    for p in sorted({p.resolve() for p in files}):
        match=legacy_match(stream,p.name)
        if not match or live_only and p.name.startswith('spill_'): continue
        if stream=='control' and (run is not None and match[1]!=run or sid is not None and int(match[2])!=sid): continue
        meta=Path(str(p)+'.meta')
        if not meta.is_file():
            missing.append(p);continue
        m=legacy_meta(stream,meta.read_bytes(),p.name)
        if not selected(m,run,sid):continue
        if p.stat().st_size!=m['num_frames']*m['frame_bytes']:
            raise ValueError(f'Legacy metadata/file size mismatch: {p}')
        result.append((p,m))
    # Old Control live filenames contain the index; use matching known layout if available.
    for p in missing:
        match=CONTROL_LEGACY.fullmatch(p.name) if stream=='control' else None
        if match and p.name.startswith('control_'):
            refs=[m for _,m in result if key(m)==(match[1],int(match[2]))]
            if refs:
                m=dict(refs[0],kind='live',first_sample_index=int(match[3]))
                m['num_frames']=segment_count(p,m['frame_bytes']);m['discarded_trailing_bytes']=p.stat().st_size%m['frame_bytes'];result.append((p,m));continue
        raise ValueError(f'Legacy file lacks start index or session format: {p}; manual recovery required')
    if not result:raise ValueError('No matching segments')
    ref=result[0][1]
    for p,m in result:
        compatible(stream,ref,m)
        if stream=='control':validate_control(m,p.name)
    rates={m.get('sample_rate_hz') for _,m in result if m.get('sample_rate_hz') is not None}
    if len(rates)>1:raise ValueError('Conflicting rates')
    if rates:ref['sample_rate_hz']=next(iter(rates))
    return result


def reconstruct(stream, items, output, expected_end=None, verify_only=False, meta_output=None):
    ref=items[0][1];stride=ref['frame_bytes']
    items=sorted(items,key=lambda x:(x[1]['first_sample_index'],x[1]['kind']!='live',str(x[0])))
    nonempty=[m for _,m in items if m['num_frames']]
    if not nonempty:raise ValueError('No complete frames')
    first=0 if stream=='control' else nonempty[0]['first_sample_index']
    cursor=first;plan=[];removed=0;gaps=0
    for p,m in items:
        start=m['first_sample_index'];end=start+m['num_frames']
        print(f'[{start}, {end}) {p.name}')
        if end==start:continue
        if start>cursor:
            gaps+=start-cursor;print(f'GAP [{cursor}, {start})')
        skip=max(0,min(cursor,end)-start)
        if skip:
            removed+=skip;print(f'OVERLAP [{start}, {start+skip}) removed from {p.name}')
        if end>cursor:plan.append((p,m,skip,end-start-skip))
        cursor=max(cursor,end)
    if expected_end is not None:
        if expected_end<cursor:raise ValueError('Observed end exceeds expected end')
        gaps+=expected_end-cursor
    print(f'Gaps={gaps}, removed_overlap_frames={removed}, observed_end={cursor}')
    if gaps:raise ValueError('Gap detected; no reconstructed file written')
    if expected_end is None:print('NOTE: trailing loss cannot be ruled out without final board index.')
    if stream=='adc':print('NOTE: ADC starts at first observed index; earlier loss cannot be ruled out.')
    if verify_only:return
    output=Path(output);meta=Path(meta_output) if meta_output else Path(str(output)+'.meta')
    if output.exists() or meta.exists():raise FileExistsError('Choose a new output filename')
    output.parent.mkdir(parents=True,exist_ok=True)
    if meta.parent.resolve()!=output.parent.resolve():raise ValueError('Metadata must share output directory')
    h=hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        data=Path(tmp)/'data.bin';sidecar=Path(tmp)/'data.meta'
        with data.open('wb') as dst:
            for p,m,skip,take in plan:
                before=p.stat()
                if before.st_size//stride!=m['num_frames']:raise ValueError(f'Input changed: {p}')
                with p.open('rb') as src:
                    src.seek(skip*stride);remaining=take*stride
                    while remaining:
                        chunk=src.read(min(remaining,CHUNK))
                        if not chunk:raise EOFError(p)
                        dst.write(chunk);h.update(chunk);remaining-=len(chunk)
                after=p.stat()
                if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError(f'Input changed: {p}')
            dst.flush();os.fsync(dst.fileno())
        n=cursor-first
        if data.stat().st_size!=n*stride:raise ValueError('Reconstructed size mismatch')
        if stream=='adc':
            m=dict(run_id=ref['run_id'],session_id=ref['session_id'],first_sample_index=first,num_frames=n,span_frames=n,rec_avg=ref['rec_avg'],frame_bytes=stride,gap_count=0,overlap_count=0,removed_overlap_frames=removed)
            if ref.get('sample_rate_hz') is not None:m['sample_rate_hz']=ref['sample_rate_hz']
            m['discarded_trailing_bytes']=sum(x.get('discarded_trailing_bytes',0) for _,x in items)
            sidecar.write_text(''.join(f'{k}={v}\n' for k,v in m.items()))
        else:
            m=dict(ref,kind='reconstructed',first_sample_index=0,num_frames=n,sha256=h.hexdigest(),gap_frames=0,overlap_frames=0,removed_overlap_frames=removed,expected_end_index=expected_end,discarded_trailing_bytes=sum(x.get('discarded_trailing_bytes',0) for _,x in items),segments=[dict(file=p.name,kind=m['kind'],first_sample_index=m['first_sample_index'],num_frames=m['num_frames'],skipped_frames=skip,written_frames=take) for p,m,skip,take in plan])
            sidecar.write_text(json.dumps(m,indent=2,allow_nan=False)+'\n')
        if output.exists() or meta.exists():raise FileExistsError('Output appeared during reconstruction')
        data.replace(output);sidecar.replace(meta)
    print(f'Saved {output}; SHA256={h.hexdigest()}')


def reconstruct_main(stream):
    p=argparse.ArgumentParser();p.add_argument('inputs',nargs='+',type=Path);p.add_argument('-o','--output',type=Path);p.add_argument('--run-id');p.add_argument('--session-id',type=int);p.add_argument('--strict',action='store_true',help='Always reject gaps; remove overlaps by index');p.add_argument('--expected-end',type=int);p.add_argument('--verify-only',action='store_true');p.add_argument('--meta-output',type=Path)
    a=p.parse_args()
    if not a.verify_only and a.output is None:p.error('-o required unless --verify-only')
    reconstruct(stream,collect(stream,a.inputs,a.run_id,a.session_id),a.output,a.expected_end,a.verify_only,a.meta_output)


def ssh_args(host,cmd):
    return ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=5','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=3',host,cmd]


def ssh(host,cmd):return subprocess.check_output(ssh_args(host,cmd))

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(CHUNK),b''):h.update(chunk)
    return h.digest()


def remote_stat(host,path):
    return ssh(host,'stat -c '+shlex.quote('%s %y')+' -- '+shlex.quote(path)).strip()


def fetch_main(stream):
    p=argparse.ArgumentParser(description='Manual spill fetch: stop the recording before running. No remote deletion.')
    p.add_argument('recordings',type=Path);p.add_argument('--host',default='ad7768');p.add_argument('--remote-dir',default='/root' if stream=='adc' else '/root/control_spill');p.add_argument('--run-id');p.add_argument('--session-id',type=int);p.add_argument('--dry-run',action='store_true')
    a=p.parse_args();local=collect(stream,[a.recordings],a.run_id,a.session_id,True);ref=local[0][1];run,sid=key(ref)
    print(f'Selected {run}, session={sid}; fetch only stopped sessions')
    remote=a.remote_dir.rstrip('/') or '/';q=shlex.quote
    paths=set(ssh(a.host,'find '+q(remote)+" -maxdepth 1 -type f \\( -name 'spill_*.bin' -o -name 'spill_*.bin.meta' -o -name 'spill_*.bin.start.meta' -o -name '"+stream+"_session_*.meta' \\) -print").decode().splitlines())
    dest=a.recordings/'spill';matched=0
    session_path=remote.rstrip('/')+'/'+session_name(stream,run,sid)
    session_raw=None;session_ref=None
    if session_path in paths:
        session_raw=ssh(a.host,'cat -- '+q(session_path));session_ref=read_session(stream,session_raw,session_path.rsplit('/',1)[-1]);compatible(stream,ref,session_ref)
    for path in sorted(paths):
        name=path.rsplit('/',1)[-1]
        if not name.endswith('.bin'):continue
        info=indexed_name(stream,name);oldraw=None;sidecars={};closed=False
        if info:
            if info[:2]!=(run,sid) or info[3]!='spill':continue
            for suffix in ('.start.meta','.meta'):
                if path+suffix in paths:sidecars[suffix]=ssh(a.host,'cat -- '+q(path+suffix))
            if sidecars:
                sm=read_segment_meta(stream,sidecars['.start.meta'],name,True) if '.start.meta' in sidecars else None
                em=read_segment_meta(stream,sidecars['.meta'],name) if '.meta' in sidecars else None
                if sm is not None and em is not None:compatible(stream,sm,em)
                m=em or sm;closed=em is not None;compatible(stream,ref,m)
            else:
                if session_ref is None:raise ValueError(f'Missing remote metadata: {name}')
                m=dict(session_ref,first_sample_index=info[2],kind='spill')
        elif legacy_match(stream,name):
            if stream=='control':
                match=CONTROL_LEGACY.fullmatch(name)
                if (match[1],int(match[2]))!=(run,sid):continue
            if path+'.meta' not in paths:
                if stream=='adc' and (session_ref is not None or any(indexed_name(stream,p.name) for p,_ in local)):
                    print(f'WARNING: unidentifiable legacy ADC spill ignored: {path}');continue
                raise ValueError(f'Unpaired legacy spill: {path}; stop recording or recover manually')
            oldraw=ssh(a.host,'cat -- '+q(path+'.meta'));m=legacy_meta(stream,oldraw,name)
            if key(m)!=(run,sid):continue
            compatible(stream,ref,m)
        else:continue
        before=remote_stat(a.host,path);nbytes=int(before.split(b' ',1)[0]);stride=m['frame_bytes']
        if (oldraw is not None or closed) and nbytes!=m['num_frames']*stride:raise ValueError(f'Remote size mismatch: {path}')
        print(f'{name}: first={m["first_sample_index"]}, frames={nbytes//stride}, bytes={nbytes}')
        matched+=1
        if a.dry_run:continue
        dest.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            t=Path(tmp)/name;out=dest/name
            with t.open('wb') as f:subprocess.run(ssh_args(a.host,'cat -- '+q(path)),stdout=f,check=True)
            if t.stat().st_size!=nbytes or remote_stat(a.host,path)!=before:raise ValueError(f'Remote file changed; stop recording first: {path}')
            if oldraw is not None:sidecars['.meta']=oldraw
            if sidecars:
                entries=[(dest/(name+suffix),raw,path+suffix) for suffix,raw in sidecars.items()]
            else:entries=[(dest/session_name(stream,run,sid),session_raw,session_path)]
            if out.exists() and digest(out)!=digest(t):raise ValueError(f'Local conflict: {out}')
            for metapath,raw,remote_meta in entries:
                if ssh(a.host,'cat -- '+q(remote_meta))!=raw:raise ValueError('Remote metadata changed')
                if metapath.exists() and metapath.read_bytes()!=raw:raise ValueError(f'Local metadata conflict: {metapath}')
            for metapath,raw,_ in entries:
                if not metapath.exists():publish_bytes(metapath,raw)
            if not out.exists():t.replace(out)
    print(f'Matched={matched}; no remote files deleted')
