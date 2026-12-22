#!/usr/bin/env python3
"""56-byte monitor stream bridge; no direct IIO access."""
import queue
import socket
import sys
import threading

FRAME_BYTES = 56
READ_BYTES = 32 * FRAME_BYTES
QUEUE_CHUNKS = 64
SOCKET_PATH = '/run/control_monitor.sock'


def main():
    chunks = queue.Queue(maxsize=QUEUE_CHUNKS)
    stopped = threading.Event()
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
        sock.connect(SOCKET_PATH)
        def reader():
            try:
                while not stopped.is_set():
                    data, _, flags, _ = sock.recvmsg(READ_BYTES)
                    if not data:
                        break
                    if flags & socket.MSG_TRUNC or len(data) % FRAME_BYTES:
                        raise RuntimeError('Invalid monitor packet')
                    while not stopped.is_set():
                        try:
                            chunks.put_nowait(data)
                            break
                        except queue.Full:
                            try:
                                chunks.get_nowait()
                            except queue.Empty:
                                pass
            except (OSError, RuntimeError) as exc:
                print(exc, file=sys.stderr, flush=True)
            finally:
                stopped.set()
        threading.Thread(target=reader, daemon=True).start()
        try:
            while not stopped.is_set() or not chunks.empty():
                try:
                    data = chunks.get(timeout=0.5)
                except queue.Empty:
                    continue
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            stopped.set()

if __name__ == '__main__':
    main()
