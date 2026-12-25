"""Keeps agents running, and moves them to another host when this one sleeps or dies.

  python supervisor.py laptop --store DIR --agent all   # register, run, hand off on sleep
  python supervisor.py cloud  --store DIR               # adopt any agent nobody is running

Elves run in practice mode (offline, pretend marketplace) unless --live is given.
"""

from __future__ import annotations

import argparse
import json
import queue
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from store import FolderStore, LeaseLost, StoreDown, open_store

HERE = Path(__file__).parent
# Records name a kind, never a command, so write access to storage doesn't mean running code on the host.
ELVES = ["shelf", "audition", "glue", "pitch", "watcher"]
WORKERS = {**{e: ["elf_worker.py", e] for e in ELVES}, "watcher-scan": ["watcher_worker.py"]}


class SleepWatcher:
    """Holds a logind delay inhibitor and calls on_sleep when PrepareForSleep(true) arrives.

    logind waits InhibitDelayMaxSec (5 seconds by default) and then suspends regardless.
    """

    def __init__(self, on_sleep):
        self.on_sleep = on_sleep
        self.inhibitor = subprocess.Popen(
            ["systemd-inhibit", "--what=sleep", "--mode=delay", "--who=elf-supervisor",
             "--why=Moving agents to the cloud", "cat"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)
        self.monitor = subprocess.Popen(
            ["setpriv", "--pdeathsig", "TERM", "gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1",
             "--object-path", "/org/freedesktop/login1"],
            stdout=subprocess.PIPE, text=True, start_new_session=True)
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        for line in self.monitor.stdout:
            if "PrepareForSleep (true" in line:
                self.on_sleep()

    def release(self):
        """Let the laptop suspend."""
        self.inhibitor.stdin.close()
        self.inhibitor.wait(timeout=2)
        self.monitor.terminate()


class Running:
    def __init__(self, name: str, record: dict, events: queue.Queue):
        self.name, self.epoch, self.crashes, self.retry_at = name, record["epoch"], 0, 0.0
        self.events, self.proc = events, None
        self.unsaved: dict | None = None  # a checkpoint storage didn't accept; sent again with the next heartbeat
        self.saved_at = time.monotonic()
        self.start(record)

    def start(self, record: dict):
        script, *args = WORKERS[record["kind"]]
        self.started = time.monotonic()
        # If the supervisor dies the kernel kills the worker too, so it can't keep answering next to the cloud's copy.
        self.proc = subprocess.Popen(["setpriv", "--pdeathsig", "KILL", sys.executable, str(HERE / script), *args],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            with self.proc.stdin as f:
                f.write(json.dumps({k: record[k] for k in ("model", "config", "conversation", "task", "progress")}))
        except BrokenPipeError:
            pass  # died at startup; the reader reports it as a crash
        self.reader = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
        self.reader.start()

    def _read(self, proc):
        for line in proc.stdout:
            try:
                self.events.put((self, proc, json.loads(line)))
            except json.JSONDecodeError:
                pass  # cut off by a crash; the previous checkpoint still stands
        proc.wait()
        self.events.put((self, proc, None))

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


class Supervisor:
    def __init__(self, host: str, store: FolderStore, adopt: bool, ttl: float):
        self.host, self.store, self.adopt, self.ttl = host, store, adopt, ttl
        self.events: queue.Queue = queue.Queue()
        self.agents: dict[str, Running] = {}
        self.stopping = threading.Event()

    def log(self, text: str):
        print(f"{time.strftime('%H:%M:%S')} [{self.host}] {text}", flush=True)

    def claim(self, name: str):
        record = self.store.claim(name, self.host, self.ttl)
        if record:
            self.log(f"running {name} from step {record['progress'].get('step', 0)} (epoch {record['epoch']})")
            self.agents[name] = Running(name, record, self.events)
        elif not self.adopt:
            r = self.store.read(name)
            self.log(f"not starting {name}: " + ("already finished" if r["done"] else f"it's running on {r['owner']}"))

    def save(self, a: Running, ttl: float | None = None, **changes):
        try:
            self.store.update(a.name, self.host, a.epoch, self.ttl if ttl is None else ttl, **changes)
            a.saved_at, a.unsaved = time.monotonic(), None
            return True
        except StoreDown as e:
            self.log(f"couldn't save {a.name}: {e}")
            a.unsaved = changes or a.unsaved
            if time.monotonic() - a.saved_at > self.ttl * 0.7:  # another host is about to take over
                self.log(f"stopping {a.name} until storage is back")
                a.kill()
                self.agents.pop(a.name, None)
            return False
        except LeaseLost:
            self.log(f"another host has {a.name}; stopping my copy")
            a.kill()
            self.agents.pop(a.name, None)
            return False

    def handle_all(self, first, crashes=True):
        """Each checkpoint is complete, so when several are waiting only an agent's newest needs saving."""
        waiting = [first]
        while not self.events.empty():
            waiting.append(self.events.get())
        newest = {id(proc): i for i, (_, proc, msg) in enumerate(waiting) if msg}
        for i, (a, proc, msg) in enumerate(waiting):
            if (msg and newest[id(proc)] == i) or (msg is None and crashes):
                self.handle(a, proc, msg)

    def handle(self, a: Running, proc, msg):
        if self.agents.get(a.name) is not a or proc is not a.proc:
            return  # left over from a worker that was already replaced
        if msg is None:
            if time.monotonic() - a.started > 60:
                a.crashes = 0  # it was healthy for a while, so start the back-off again
            a.crashes += 1
            delay = min(30, 2 ** (a.crashes - 1))
            a.retry_at = time.monotonic() + delay
            self.log(f"{a.name} crashed; restarting in {delay}s")
        elif self.save(a, progress=msg["progress"], conversation=msg["conversation"], done=msg["done"],
                       **({"model": msg["model"]} if msg.get("model") else {}),
                       **({"ttl": 0} if msg["done"] else {})):
            if msg["done"]:
                self.log(f"{a.name} finished")
                self.agents.pop(a.name)

    def run(self):
        next_beat = next_look = 0.0
        while not self.stopping.is_set() and (self.adopt or self.agents):
            try:
                self.handle_all(self.events.get(timeout=0.1))
            except queue.Empty:
                pass
            now = time.monotonic()
            for a in list(self.agents.values()):
                if a.retry_at and now >= a.retry_at:
                    a.retry_at = 0.0
                    try:
                        a.start({**self.store.read(a.name), **(a.unsaved or {})})
                    except StoreDown:
                        a.retry_at = now + 5
            if now >= next_beat:
                next_beat = now + self.ttl / 4
                for a in list(self.agents.values()):
                    self.save(a, **(a.unsaved or {}))
            if self.adopt and now >= next_look:
                next_look = now + self.ttl / 4
                try:
                    for name in self.store.names():
                        if name not in self.agents:
                            next_look = now + min(5, self.ttl / 4)  # another host has it: watch closely
                            self.claim(name)
                except StoreDown as e:
                    self.log(f"can't look for agents: {e}")
        self.hand_off()

    def hand_off(self):
        """Stop every agent, save what they last reported, and release them for the other host."""
        started = time.monotonic()
        for a in list(self.agents.values()):
            a.kill()
        for a in self.agents.values():
            a.reader.join(timeout=1)  # so everything it reported is in the queue
        if not self.events.empty():
            self.handle_all(self.events.get(), crashes=False)

        def release(a):
            if self.save(a, ttl=0, **(a.unsaved or {})):
                self.log(f"handed off {a.name} in {time.monotonic() - started:.2f}s")

        if self.agents:  # all at once, because the network may go down moments after the sleep signal
            with ThreadPoolExecutor(len(self.agents)) as pool:
                list(pool.map(release, list(self.agents.values())))
        self.agents.clear()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("role", choices=["laptop", "cloud"])
    p.add_argument("--store", required=True)
    p.add_argument("--agent", choices=["all", *WORKERS])
    p.add_argument("--name", help="for a second copy of the same agent")
    p.add_argument("--live", action="store_true", help="use the elves' real Agentverse identities")
    p.add_argument("--limit", type=int, default=20, help="how many listings watcher-scan checks")
    p.add_argument("--ttl", type=float, help="seconds of silence before another host takes over (default 20, or 180 with a bucket)")
    args = p.parse_args()

    store = open_store(args.store)
    args.ttl = args.ttl or (20 if isinstance(store, FolderStore) else 180)
    sup = Supervisor(args.role, store, adopt=args.role == "cloud", ttl=args.ttl)
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1):  # SIGUSR1 rehearses a sleep
        signal.signal(s, lambda *_: sup.stopping.set())
    sleep = None
    if args.role == "laptop":
        if not args.agent:
            p.error("laptop needs --agent")
        sleep = SleepWatcher(sup.stopping.set)
    if args.agent:
        if not args.live and args.agent != "watcher-scan" and not isinstance(store, FolderStore):
            p.error("practice mode passes messages through files, so it needs a folder")
        if args.agent == "all" and args.name:
            p.error("--name needs a single --agent")
        config = {"mode": "live" if args.live else "practice", "wire": "" if args.live else str(store.root.resolve() / "wire")}
        for kind in ELVES if args.agent == "all" else [args.agent]:
            name = args.name or kind
            if not store.read(name):
                scan = kind == "watcher-scan"
                store.register(name, {
                    "kind": kind, "model": None, "config": {"limit": args.limit} if scan else config,
                    "conversation": [{"role": "user", "content": "report"}] if scan else [],
                    "task": "Check whether Crewbase listings are live" if scan else "Answer chat messages",
                    "progress": {}})
                sup.log(f"registered {name}")
            elif kind in ELVES and store.read(name)["config"]["mode"] != config["mode"]:
                p.error(f"{name} was registered in {store.read(name)['config']['mode']} mode; use a different --store")
            sup.claim(name)
    try:
        sup.run()
    finally:
        if sleep:
            sleep.release()


if __name__ == "__main__":
    main()
