#!/usr/bin/env python3
"""SSH bridge: preserve each UNIX seqpacket with a little-endian length prefix."""
import argparse
import os
import select
import socket
import struct
import sys


def main():
    p = argparse.ArgumentParser()
    p.add_argument('command')
    p.add_argument('--mask', default='ffff')
    p.add_argument('--rec-avg', type=int, default=1)
    p.add_argument('--socket', default='/run/control_record.sock')
    p.add_argument('--sample-rate-hz', type=float)
    a = p.parse_args()
    if a.command not in ('S', 'R', 'Q', 'T'):
        p.error('expected S, R, Q or T')
    if not 1 <= a.rec_avg <= 1024:
        p.error('rec-avg must be 1..1024')
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
        s.connect(a.socket)
        cmd = a.command if a.command in ('Q','T') else f'{a.command} {a.mask} {a.rec_avg}'
        if a.command == 'S' and a.sample_rate_hz is not None:
            cmd += f' {a.sample_rate_hz:.17g}'
        s.sendall(cmd.encode('ascii'))
        if a.command in ('Q','T'):
            print(s.recv(4096).decode('ascii'), flush=True)
            return 0
        pending = bytearray()
        while True:
            ready, _, _ = select.select([s, 0], [], [])
            if 0 in ready:
                data = os.read(0, 4096)
                if not data:
                    return 0
                pending.extend(data)
                while b'\n' in pending:
                    line, _, tail = pending.partition(b'\n')
                    pending = bytearray(tail)
                    if not line.startswith(b'A ') or not line[2:].isdigit():
                        raise ValueError('invalid ACK')
                    s.sendall(line)
                if len(pending) > 128:
                    raise ValueError('invalid ACK length')
            if s in ready:
                data, _, flags, _ = s.recvmsg(4096)
                if not data:
                    return 0
                if flags & socket.MSG_TRUNC:
                    raise ValueError('truncated packet')
                sys.stdout.buffer.write(struct.pack('<I', len(data)) + data)
                sys.stdout.buffer.flush()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)
