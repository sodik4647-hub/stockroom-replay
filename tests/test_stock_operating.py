"""Portable launcher, same local path lock, read-only and durable lifecycle."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from stock_qa_support import ManagedStock, READY, ROOT
from test_stock_ledger_http import SKU,NAME,D2

PRODUCT={"revision":0,"sku":SKU,"name":NAME,"reorderAt":2}


@unittest.skipUnless(os.name=="posix","The packaged run.sh is a POSIX launcher")
class StockLauncherAcceptance(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix="stockroom-replay-launch-")
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.cwd=self.root/"Папка терминала"
        self.data_home=self.root/"Отдельный склад"
        self.explicit=self.root/"Склад мастерской — тест.json"
        self.cwd.mkdir()
        self.env={**os.environ,"HOME":str(self.root),"XDG_DATA_HOME":str(self.data_home),
                  "PYTHONNOUSERSITE":"1","PYTHONDONTWRITEBYTECODE":"1","PYTHONIOENCODING":"utf-8"}

    @contextmanager
    def launch(self,args=(),shell=False):
        command=(["sh"] if shell else [])+[str(ROOT/"run.sh"),*args]
        log=self.root/"launcher stdout.txt"
        with log.open("wb") as stream:
            process=subprocess.Popen(command,cwd=self.cwd,env=self.env,stdin=subprocess.DEVNULL,
                                     stdout=stream,stderr=subprocess.STDOUT)
        try:
            until=time.monotonic()+7
            while time.monotonic()<until and process.poll() is None:
                if found:=READY.search(log.read_text(encoding="utf-8",errors="replace")):
                    proxy=ManagedStock(self.root); proxy.port=int(found[1]); yield proxy; return
                time.sleep(.025)
            self.fail(log.read_text(encoding="utf-8",errors="replace"))
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    self.assertEqual(process.wait(5),0,log.read_text(encoding="utf-8",errors="replace"))
                except subprocess.TimeoutExpired:
                    process.terminate(); process.wait(5)
                    raise

    def test_default_data_is_outside_code_and_returns_after_normal_restart(self):
        safe=self.data_home/"stockroom-replay"/"workspace.json"
        self.assertTrue((ROOT/"run.sh").stat().st_mode & 0o100)
        with self.launch() as app:
            self.assertFalse(safe.exists())
            self.assertEqual(app.json_call("GET","/api/state")[1]["revision"],0)
            self.assertFalse(safe.exists())
            code,stored=app.json_call("PUT","/api/products",PRODUCT)
            self.assertEqual(code,200,stored)
            self.assertEqual(stored["revision"],1)
            self.assertTrue(safe.is_file())
            self.assertEqual(stat.S_IMODE(safe.stat().st_mode),0o600)
            self.assertFalse((ROOT/"workspace.json").exists())
            self.assertEqual(list(self.cwd.iterdir()),[])
        raw=safe.read_bytes(),safe.stat().st_mtime_ns
        with self.launch(shell=True) as app:
            self.assertEqual(app.json_call("GET","/api/state"),(200,stored))
            self.assertEqual((safe.read_bytes(),safe.stat().st_mtime_ns),raw)

    def test_explicit_path_leaves_no_default_dir_and_has_single_active_writer(self):
        opts=("--db",str(self.explicit))
        with self.launch(opts,shell=True) as app:
            code,stored=app.json_call("PUT","/api/products",PRODUCT)
            self.assertEqual(code,200,stored)
            before=self.explicit.read_bytes()
            blocked=subprocess.run([sys.executable,"-S","-B",str(ROOT/"server.py"),"--port","0",*opts],
                                   cwd=self.cwd,env=self.env,capture_output=True,encoding="utf-8",timeout=8)
            self.assertNotEqual(blocked.returncode,0,blocked.stdout)
            self.assertNotIn("Traceback",blocked.stderr)
            self.assertEqual(self.explicit.read_bytes(),before)
        self.assertFalse(self.data_home.exists())
        self.assertEqual(json.loads(before)["products"],stored["products"])
        with self.launch(opts) as app:
            self.assertEqual(app.json_call("GET","/api/state"),(200,stored))

    def test_readonly_plan_serves_snapshot_and_backups_but_refuses_new_movement(self):
        opts=("--db",str(self.explicit))
        with self.launch(opts) as app:
            code,stored=app.json_call("PUT","/api/products",PRODUCT)
            self.assertEqual(code,200,stored)
        self.explicit.chmod(0o444)
        raw=self.explicit.read_bytes(),self.explicit.stat().st_mtime_ns
        try:
            with self.launch(opts) as app:
                self.assertEqual(app.json_call("GET","/api/state"),(200,stored))
                self.assertEqual(app.json_call("POST","/api/snapshot",{"revision":1,"date":D2})[0],200)
                self.assertEqual(app.request("GET","/api/backup")[0],200)
                result,problem=app.json_call("POST","/api/movements",{"revision":1,"sku":SKU,"date":D2,
                    "kind":"receipt","quantity":1,"reference":"READONLY-REF","note":"Учебная поставка"})
                self.assertEqual(result,503,problem)
                self.assertEqual((self.explicit.read_bytes(),self.explicit.stat().st_mtime_ns),raw)
        finally:
            self.explicit.chmod(0o600)


if __name__=="__main__":
    unittest.main()
