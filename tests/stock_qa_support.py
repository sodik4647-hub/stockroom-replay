"""Stockroom Replay acceptance harness: one real subprocess, only loopback and disposable data."""

import http.client
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
READY = re.compile(r"^Stockroom Replay: http://127\.0\.0\.1:(\d+)$", re.MULTILINE)


class ManagedStock:
    def __init__(self, directory, name="Склад мастерской.json"):
        self.directory = Path(directory)
        self.data = self.directory / name
        self.log = self.directory / ("stockroom-replay-" + self.data.stem + ".log")
        self.process = None
        self.port = None

    @property
    def origin(self):
        assert self.port
        return f"http://{HOST}:{self.port}"

    def start(self, port=0):
        if self.process is not None:
            raise RuntimeError("A running instance must stop before it restarts")
        self.port = None
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(
                [os.environ.get("SR_SERVER_PYTHON", sys.executable), "-B", "-u",
                 str(ROOT / "server.py"), "--port", str(port), "--db", str(self.data)],
                cwd=self.directory, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + 7
            while time.monotonic() < deadline and self.process.poll() is None:
                if match := READY.search(self.log.read_text(encoding="utf-8", errors="replace")):
                    self.port = int(match[1])
                    code, payload = self.json_call("GET", "/api/state")
                    if code == 200 and type(payload.get("revision")) is int:
                        return self
                time.sleep(.025)
            raise RuntimeError(self.log.read_text(encoding="utf-8", errors="replace"))
        except BaseException:
            self.stop()
            raise

    def stop(self, graceful=False):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if process.poll() is None:
                if graceful and os.name == "posix":
                    process.send_signal(signal.SIGINT)
                else:
                    process.terminate()
            return process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
            raise

    def request(self, method, path, data=None, *, content_type="application/json"):
        headers = {}
        raw = None
        if data is not None:
            raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            headers = {"Content-Type":content_type,"Origin":self.origin}
        conn = http.client.HTTPConnection(HOST, self.port, timeout=5)
        try:
            conn.request(method,path,body=raw,headers=headers)
            response=conn.getresponse()
            return response.status,{k.lower():v for k,v in response.getheaders()},response.read()
        finally:
            conn.close()

    def json_call(self, method, path, data=None):
        status, headers, raw = self.request(method,path,data)
        if not headers.get("content-type","").startswith("application/json"):
            raise AssertionError(f"{method} {path} returned {status} {headers.get('content-type')}: {raw[:240]!r}")
        return status,json.loads(raw)

    def checkpoint(self):
        if self.data.is_file():
            return (self.data.read_bytes(),self.data.stat().st_mtime_ns)
        return None


class StockCase(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="stockroom-replay-qa-")
        self.addCleanup(temporary.cleanup)
        self.scratch=Path(temporary.name)/"Данные с пробелами"
        self.scratch.mkdir()
        self.app=ManagedStock(self.scratch)
        self.addCleanup(self.app.stop)
        self.app.start()

    def call(self, method, path, data=None, status=200):
        actual, reply=self.app.json_call(method,path,data)
        self.assertEqual(actual,status,reply)
        return reply

    def state(self):
        value=self.call("GET","/api/state")
        self.assertIs(type(value["revision"]),int)
        return value

    def apply(self, method, path, data=None, *, revision=None, status=200):
        if revision is None:
            revision=self.state()["revision"]
        return self.call(method,path,{"revision":revision,**(data or {})},status=status)
