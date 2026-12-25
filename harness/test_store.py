"""Checks takeovers and stale writes on either kind of storage:  python test_store.py gs://bucket   (or a folder)
Uses, then leaves behind, one finished record called storetest-<time>."""

import sys
import time

from store import LeaseLost, open_store

where = sys.argv[1]
name = f"storetest-{int(time.time())}"
laptop, cloud = open_store(where), open_store(where)
assert laptop.read(name) is None
laptop.register(name, {"kind": "test", "progress": {}})
try:
    cloud.register(name, {"kind": "test", "progress": {}})
    raise AssertionError("registered twice")
except ValueError:
    pass
assert name in cloud.names()
a = laptop.claim(name, "laptop", 60)
assert a["epoch"] == 1 and cloud.claim(name, "cloud", 60) is None, "claimed while leased"
began = time.monotonic()
for i in range(10):
    laptop.update(name, "laptop", 1, 60, progress={"step": i})
print(f"10 saves in {time.monotonic() - began:.1f}s")
laptop.update(name, "laptop", 1, 0)
b = cloud.claim(name, "cloud", 1)
assert b["epoch"] == 2 and b["progress"] == {"step": 9}
try:
    laptop.update(name, "laptop", 1, 60, progress={})
    raise AssertionError("a stale laptop overwrote the cloud")
except LeaseLost:
    pass
time.sleep(1.2)
assert laptop.claim(name, "laptop", 60)["epoch"] == 3, "an expired lease can be taken"
laptop.update(name, "laptop", 3, 0, done=True)
assert cloud.claim(name, "cloud", 60) is None
print("store: PASS", name)
