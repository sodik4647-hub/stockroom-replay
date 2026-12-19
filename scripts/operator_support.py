"""Loopback helpers for the synthetic Stockroom Replay operator tests."""

from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
import json
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
ADDRESS = re.compile(r'^Stockroom Replay: http://127\.0\.0\.1:(\d+)$', re.M)


def http(port, method, route, payload=None, *, status=200, raw=False):
    body = payload
    if payload is not None and not isinstance(payload, bytes):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json'} if body is not None else {}
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request(method, route, body=body, headers=headers)
        res = conn.getresponse(); contents = res.read()
        assert res.status == status, (method,route,status,res.status,contents[:400])
        return (dict(res.getheaders()),contents) if raw else json.loads(contents)
    finally:
        conn.close()


@contextmanager
def launched(db, *, start_argv=None, port=0):
    db=db.resolve(); log=db.with_suffix('.startup.log')
    args=start_argv or [sys.executable,'-B',str(ROOT/'server.py')]
    with log.open('wb') as stdout:
        proc=subprocess.Popen([*args,'--port',str(port),'--db',str(db)],cwd=db.parent,
                              stdin=subprocess.DEVNULL,stdout=stdout,stderr=subprocess.STDOUT)
    try:
        until=time.monotonic()+8
        while time.monotonic()<until and proc.poll() is None:
            match=ADDRESS.search(log.read_text(encoding='utf-8'))
            if match:
                yield int(match.group(1)); return
            time.sleep(.025)
        raise RuntimeError(log.read_text(encoding='utf-8'))
    finally:
        if proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait(timeout=5)


def cli(*args, expected=0, cwd):
    result=subprocess.run([sys.executable,'-B',str(ROOT/'server.py'),*map(str,args)],cwd=cwd,
                          stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=10)
    assert (result.returncode==0)==(expected==0),(args,result.returncode,result.stdout,result.stderr)
    return result.stdout


def state(port): return http(port,'GET','/api/state')
def fixture(name): return (ROOT/'examples'/f'{name}.csv').read_text(encoding='utf-8')
