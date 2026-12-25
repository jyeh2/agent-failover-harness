"""Shared checkpoint storage: a folder for practice, or a Google Cloud Storage bucket (gs://name).

Each agent has one JSON record holding its checkpoint and a lease. The epoch goes up on every takeover,
and a save from an older epoch is refused, so a laptop that wakes up late can't overwrite the cloud's work.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path


class LeaseLost(Exception):
    pass


class StoreDown(Exception):
    """Storage can't be reached right now."""


def open_store(where: str):
    return BucketStore(where[5:].strip("/")) if where.startswith("gs://") else FolderStore(where)


def new_record(record: dict) -> dict:
    return {**record, "epoch": 0, "owner": None, "expires": 0, "done": False, "history": []}


def take(r: dict | None, host: str, ttl: float) -> bool:
    if not r or r["done"] or (r["owner"] and r["expires"] > time.time()):
        return False
    reason = "lease expired" if r["owner"] else "free"
    r.update(epoch=r["epoch"] + 1, owner=host, expires=time.time() + ttl)
    r["history"].append({"host": host, "epoch": r["epoch"], "why": reason, "at": time.time(), "progress": r["progress"]})
    del r["history"][:-10]
    return True


def change(r: dict | None, name: str, host: str, epoch: int, ttl: float, changes: dict) -> dict:
    if not r or r["owner"] != host or r["epoch"] != epoch:
        raise LeaseLost(name)
    r = {**r, **changes, "expires": time.time() + ttl}
    if ttl == 0:
        r["owner"] = None
    return r


class FolderStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)  # holds what people said to the elves

    @contextmanager
    def _lock(self):
        with open(self.root / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def _write(self, name: str, record: dict) -> None:
        tmp = self.root / f".{name}.tmp"
        with open(tmp, "w") as f:
            json.dump(record, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.root / f"{name}.json")

    def read(self, name: str) -> dict | None:
        try:
            return json.loads((self.root / f"{name}.json").read_text())
        except FileNotFoundError:
            return None

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.root.glob("*.json"))

    def register(self, name: str, record: dict) -> None:
        with self._lock():
            if self.read(name):
                raise ValueError(f"agent '{name}' is already registered")
            self._write(name, new_record(record))

    def claim(self, name: str, host: str, ttl: float) -> dict | None:
        """Take over an unfinished agent if nobody holds a live lease on it."""
        with self._lock():
            r = self.read(name)
            if not take(r, host, ttl):
                return None
            self._write(name, r)
            return r

    def update(self, name: str, host: str, epoch: int, ttl: float, **changes) -> None:
        """Save a checkpoint and renew the lease. With ttl=0 the lease is released."""
        with self._lock():
            self._write(name, change(self.read(name), name, host, epoch, ttl, changes))


class BucketStore:
    """Every write names the version it replaces, so Google refuses it if another host wrote in between."""

    API = "https://storage.googleapis.com"
    TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"

    def __init__(self, bucket: str):
        import requests
        self.bucket, self.http, self.error = bucket, requests.Session(), requests.RequestException
        self.known: dict[str, tuple[dict, str]] = {}  # last version written, which saves reading before each write
        self.token, self.token_until = "", 0.0

    def _auth(self) -> dict:
        if time.time() > self.token_until:
            try:  # on a Google VM
                t = self.http.get(self.TOKEN_URL, headers={"Metadata-Flavor": "Google"}, timeout=2).json()
                self.token, self.token_until = t["access_token"], time.time() + t["expires_in"] - 120
            except (self.error, KeyError, ValueError):  # on the laptop
                try:
                    got = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, timeout=20)
                except (OSError, subprocess.TimeoutExpired):
                    got = None
                if not got or got.returncode:
                    raise StoreDown("no Google credentials here") from None
                self.token, self.token_until = got.stdout.strip(), time.time() + 1800
        return {"Authorization": f"Bearer {self.token}"}

    def _call(self, method: str, path: str, ok=(200,), **kwargs):
        problem = ""
        for attempt in range(5):
            headers = self._auth()
            try:
                r = self.http.request(method, self.API + path, headers=headers, timeout=10, **kwargs)
                if r.status_code in ok:
                    return r
                problem = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code == 401:
                    self.token_until = 0
                elif r.status_code not in (408, 429) and r.status_code < 500:
                    break
            except self.error as e:
                problem = type(e).__name__
            time.sleep(0.3 * 2 ** attempt)
        raise StoreDown(problem)

    def _get(self, name: str) -> tuple[dict | None, str]:
        r = self._call("GET", f"/storage/v1/b/{self.bucket}/o/{name}.json", (200, 404), params={"alt": "media"})
        return (None, "0") if r.status_code == 404 else (r.json(), r.headers["x-goog-generation"])

    def _put(self, name: str, record: dict, version: str) -> bool:
        r = self._call("POST", f"/upload/storage/v1/b/{self.bucket}/o", (200, 412),
                       params={"uploadType": "media", "name": f"{name}.json", "ifGenerationMatch": version}, json=record)
        if r.status_code == 412:
            self.known.pop(name, None)
            return False
        self.known[name] = (record, r.json()["generation"])
        return True

    def read(self, name: str) -> dict | None:
        return self._get(name)[0]

    def names(self) -> list[str]:
        items = self._call("GET", f"/storage/v1/b/{self.bucket}/o", params={"fields": "items/name"}).json().get("items", [])
        return sorted(i["name"][:-5] for i in items if i["name"].endswith(".json"))

    def register(self, name: str, record: dict) -> None:
        if not self._put(name, new_record(record), "0"):
            raise ValueError(f"agent '{name}' is already registered")

    def claim(self, name: str, host: str, ttl: float) -> dict | None:
        r, version = self._get(name)
        return r if take(r, host, ttl) and self._put(name, r, version) else None

    def update(self, name: str, host: str, epoch: int, ttl: float, **changes) -> None:
        for _ in range(4):
            # On a conflict, read again: it is either our own retried write or another host's takeover.
            r, version = self.known.get(name) or self._get(name)
            if self._put(name, change(r, name, host, epoch, ttl, changes), version):
                return
        raise StoreDown("kept conflicting")
