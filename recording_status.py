#!/usr/bin/env python3
"""Board-side one-shot status/stop; no IIO access, no polling."""
import argparse
import json
import socket
import subprocess
import sys

def query(stream, command='T'):
    path='/run/ad7768_stream.sock' if stream=='adc' else '/run/control_record.sock'
    kind=socket.SOCK_STREAM if stream=='adc' else socket.SOCK_SEQPACKET
    with socket.socket(socket.AF_UNIX,kind) as s:
        s.settimeout(4)
        try:s.connect(path)
        except (FileNotFoundError,ConnectionRefusedError):
            if stream=='adc' and command=='T':
                p=subprocess.run(['pgrep','-f',r'^/root/ad7768_recordd_v[0-9]+( |$)'],capture_output=True)
                if p.returncode==1:return {'state':'IDLE','daemon_running':False}
            raise
        s.sendall(command.encode('ascii'))
        if stream=='control':raw=s.recv(8192)
        else:
            parts=[]
            while True:
                x=s.recv(8192)
                if not x:break
                parts.append(x)
            raw=b''.join(parts)
    if command=='Q':
        if raw.strip()!=b'OK stopped':raise RuntimeError(raw.decode(errors='replace') or 'stop unconfirmed')
        return {'state':'IDLE','confirmed':True}
    status=json.loads(raw)
    if status['state'] not in ('IDLE','LIVE','SPILL','FAILED'):raise ValueError('Invalid state')
    status['daemon_running']=True
    return status

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stream',choices=['adc','control']);p.add_argument('command',choices=['T','Q'],default='T',nargs='?');a=p.parse_args()
    try:print(json.dumps(query(a.stream,a.command)))
    except Exception as e:print(str(e),file=sys.stderr);sys.exit(1)
