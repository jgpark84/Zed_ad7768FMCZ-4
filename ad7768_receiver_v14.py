#!/usr/bin/env python3
import argparse
import os
import signal
import select
import json
import subprocess
import sys
import time
from pathlib import Path
from recording_index_common import write_segment_meta

FRAME_BYTES = 16
HANDSHAKE_BYTES = 104
HANDSHAKE_MAGIC = b"AD7768IX"
stop_requested = False

def read_exact(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError("stream ended during handshake")
        buf.extend(chunk)
    return bytes(buf)

def send_ack(stream, next_sample_index):
    msg = b"ACKIDX00" + int(next_sample_index).to_bytes(8, "little", signed=False)
    stream.write(msg)
    stream.flush()


def on_signal(signum, frame):
    global stop_requested
    stop_requested = True

def parse_args():
    p = argparse.ArgumentParser(
        description="AD7768 PC receiver for persistent board-side daemon."
    )
    p.add_argument("--host", default="ad7768")
    p.add_argument("--remote-client",
                   default="/root/ad7768_stream_client_v4")
    p.add_argument("-a", "--avg", type=int, default=1024)
    p.add_argument("-o", "--out-dir", default="recordings")
    p.add_argument("--prefix", default="record")
    p.add_argument("--segment-seconds", type=float, default=60.0)
    p.add_argument("--fsync-seconds", type=float, default=5.0)
    p.add_argument("--reconnect-seconds", type=float, default=2.0)
    p.add_argument("--resume-run")
    p.add_argument("--resume-session", type=int)
    return p.parse_args()

def open_segment(out_dir, prefix, run_id, session_id, first):
    path = out_dir / f"{prefix}_idx_{run_id}_{session_id}_{first:016d}.bin"
    return path, open(path, "xb", buffering=1024 * 1024)

def close_segment(f, sync=False):
    if f is None:
        return
    f.flush()
    if sync:
        os.fsync(f.fileno())
    f.close()

def board_status(args,op='T'):
    r=subprocess.run(['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=4',args.host,
                      'python3 /root/recording_status.py adc '+op],capture_output=True,text=True,timeout=8)
    if r.returncode==255: raise ConnectionError(r.stderr.strip() or 'SSH unavailable')
    if r.returncode: raise RuntimeError(r.stderr.strip() or 'ADC status failed')
    return json.loads(r.stdout)

def stop_remote_recording(args):
    try:
        board_status(args,'Q');return True
    except Exception as e:
        print('Board stop not confirmed:',e,file=sys.stderr);return False

def main():
    args = parse_args()
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    identity = None
    if bool(args.resume_run)!=bool(args.resume_session): raise ValueError("resume requires run and session")
    seg_index = 0
    total_frames = 0
    reconnects = 0

    while not stop_requested:
        try:
            status=board_status(args);expected=(args.resume_run,args.resume_session,args.avg) if args.resume_run else identity
            if expected:
                if status['state'] not in ('LIVE','SPILL') or tuple(status['session'][k] for k in ('run_id','session_id','rec_avg'))!=expected:
                    raise RuntimeError('ADC session no longer matches')
                if identity is None and status['state']!='SPILL':raise RuntimeError('Explicit resume requires SPILL')
            elif status['state']!='IDLE':raise RuntimeError('ADC recording already active; use Resume or Stop')
        except (OSError,subprocess.TimeoutExpired) as e:
            if identity is None:raise
            time.sleep(args.reconnect_seconds);continue
        cmd = ["ssh", args.host, args.remote_client]
        print("Connecting:", " ".join(cmd), file=sys.stderr)

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=0,
        )

        if proc.stdout is None or proc.stdin is None:
            return 1

        try:
            hdr = read_exact(proc.stdout, HANDSHAKE_BYTES)
        except EOFError as e:
            print(f"Handshake failed: {e}", file=sys.stderr)
            if proc.poll() is None:
                proc.terminate()
            time.sleep(args.reconnect_seconds)
            continue

        if hdr[:8] != HANDSHAKE_MAGIC:
            print("Handshake magic mismatch", file=sys.stderr)
            if proc.poll() is None:
                proc.terminate()
            time.sleep(args.reconnect_seconds)
            continue

        board_first_index = int.from_bytes(hdr[8:16], "little", signed=False)
        board_rec_avg = int.from_bytes(hdr[16:24], "little", signed=False)
        board_run_id = hdr[24:88].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        board_ring_frames = int.from_bytes(hdr[88:96], "little", signed=False)
        board_session_id = int.from_bytes(hdr[96:104], "little", signed=False)

        print(
            f"Handshake: run_id={board_run_id}, "
            f"session_id={board_session_id}, "
            f"first_sample_index={board_first_index}, "
            f"rec_avg={board_rec_avg}, "
            f"ring_frames={board_ring_frames}",
            file=sys.stderr
        )

        current=(board_run_id,board_session_id,board_rec_avg)
        expected=(args.resume_run,args.resume_session,args.avg) if args.resume_run else identity
        if (expected is not None and expected!=current) or args.avg!=board_rec_avg:
            proc.terminate(); proc.wait(); raise ValueError("ADC session or average changed; check board")
        identity=current
        seg_file = None
        seg_path = None
        seg_start = 0.0
        last_fsync = 0.0
        seg_frames = 0
        seg_first_index = None
        next_sample_index = board_first_index
        carry = bytearray()

        try:
            while not stop_requested:
                if not select.select([proc.stdout],[],[],0.2)[0]:continue
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break

                carry.extend(chunk)
                complete = (len(carry) // FRAME_BYTES) * FRAME_BYTES
                if not complete:
                    continue

                if seg_file is None:
                    seg_path, seg_file = open_segment(
                        out_dir, args.prefix, board_run_id, board_session_id, next_sample_index)
                    seg_start = time.monotonic()
                    last_fsync = seg_start
                    seg_frames = 0
                    seg_first_index = next_sample_index
                    seg_meta=dict(run_id=board_run_id,session_id=board_session_id,rec_avg=board_rec_avg,frame_bytes=FRAME_BYTES,channel_count=4,channel_mask=15,first_sample_index=seg_first_index,sample_rate_hz=256000.0/board_rec_avg)
                    write_segment_meta('adc',seg_path,seg_meta,True)
                    print(f"Opened: {seg_path}", file=sys.stderr)

                if complete:
                    seg_file.write(carry[:complete])
                    nframes = complete // FRAME_BYTES
                    total_frames += nframes
                    seg_frames += nframes
                    next_sample_index += nframes
                    del carry[:complete]

                    try:
                        send_ack(proc.stdin, next_sample_index)
                    except (BrokenPipeError, OSError):
                        break

                now = time.monotonic()

                # Keep the live network/ACK path non-blocking.
                # Do not fsync while recording is active; the final intentional
                # stop performs a synchronous fsync of the last open segment.
                if now - last_fsync >= args.fsync_seconds:
                    seg_file.flush()
                    last_fsync = now

                if now - seg_start >= args.segment_seconds:
                    close_segment(seg_file)
                    write_segment_meta("adc",seg_path,dict(seg_meta,num_frames=seg_frames))
                    print(
                        f"Closed: {seg_path} "
                        f"({seg_frames} frames, "
                        f"{seg_frames * FRAME_BYTES} bytes, "
                        f"first_index={seg_first_index})",
                        file=sys.stderr)
                    seg_index += 1
                    seg_file = None
                    seg_path = None

        finally:
            if seg_file is not None:
                close_segment(seg_file, sync=True)
                if Path(str(seg_path)+".start.meta").is_file() and seg_path.stat().st_size==seg_frames*FRAME_BYTES:
                    write_segment_meta("adc",seg_path,dict(seg_meta,num_frames=seg_frames))
                print(
                    f"Closed: {seg_path} "
                    f"({seg_frames} frames, "
                    f"{seg_frames * FRAME_BYTES} bytes, "
                    f"first_index={seg_first_index})",
                    file=sys.stderr)
                seg_index += 1

            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        if stop_requested:
            break

        reconnects += 1
        print(
            f"Stream lost. Reconnect #{reconnects} in "
            f"{args.reconnect_seconds:g} s...",
            file=sys.stderr)

        deadline = time.monotonic() + args.reconnect_seconds
        while not stop_requested and time.monotonic() < deadline:
            time.sleep(0.1)

    # Intentional PC-side stop: tell daemon to end the recording session,
    # so it does not spill forever after Ctrl+C.
    print("Stopping board recording session...", file=sys.stderr)
    if identity is not None and not stop_remote_recording(args):return 1

    print(
        f"Stopped. total_frames={total_frames}, "
        f"total_bytes={total_frames * FRAME_BYTES}, "
        f"reconnects={reconnects}",
        file=sys.stderr)

    return 0

if __name__ == "__main__":
    raise SystemExit(main())
