"""Rehearses three failures with the real Watcher checks, all on this machine. Nothing touches Google Cloud.

  python demo.py
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from store import FolderStore, LeaseLost

HERE = Path(__file__).parent
STEPS = 20


def wait(check, timeout=50):
    end = time.time() + timeout
    while time.time() < end:
        if value := check():
            return value
        time.sleep(0.03)
    raise TimeoutError("timed out")


def scenario(kind):
    with tempfile.TemporaryDirectory() as d:
        store, procs = FolderStore(d + "/store"), []
        log = open(d + "/log", "w+")

        def launch(role, *extra):
            procs.append(subprocess.Popen([sys.executable, str(HERE / "supervisor.py"), role, "--store", str(store.root),
                                           "--ttl", "4", *extra], stdout=log, stderr=log))
            return procs[-1]

        def step():
            return (store.read("watcher") or {"progress": {}})["progress"].get("step", 0)

        try:
            laptop = launch("laptop", "--agent", "watcher-scan", "--name", "watcher", "--limit", str(STEPS))
            wait(lambda: step() >= 4)
            launch("cloud")
            if kind == "sleep":
                laptop.send_signal(signal.SIGUSR1)
            elif kind == "power loss":
                laptop.kill()
            else:
                kids = subprocess.run(["pgrep", "-P", str(laptop.pid), "-f", "watcher_worker"],
                                      capture_output=True, text=True).stdout.split()
                assert len(kids) == 1, kids
                os.kill(int(kids[0]), signal.SIGKILL)
            r = wait(lambda: (x := store.read("watcher")) and x["done"] and x)
            hosts = [h["host"] for h in r["history"]]
            assert hosts == (["laptop"] if kind == "worker crash" else ["laptop", "cloud"]), hosts
            checked = [x["address"] for x in r["progress"]["results"]]
            assert checked == [t[0] for t in r["progress"]["targets"]] and len(checked) == STEPS
            assert [m["role"] for m in r["conversation"]] == ["user", "assistant"]
            if len(hosts) == 2:
                assert r["history"][1]["progress"]["step"] >= 4, "cloud started over"
                try:
                    store.update("watcher", "laptop", 1, 4, progress={})
                    raise AssertionError("a stale laptop overwrote the cloud")
                except LeaseLost:
                    pass
            result = "PASS  " + r["conversation"][-1]["content"]
        except Exception as e:
            result = f"FAIL  {e!r}"
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
            for p in procs:
                p.wait(timeout=10)
        log.seek(0)
        return f"--- {kind}: {result}\n{log.read()}"


if __name__ == "__main__":
    with ThreadPoolExecutor() as pool:
        out = list(pool.map(scenario, ["sleep", "power loss", "worker crash"]))
    print("\n".join(out))
    sys.exit(any("FAIL  " in o for o in out))
