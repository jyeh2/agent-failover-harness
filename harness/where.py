"""Shows where each elf is running and its latest moves:  python where.py gs://bucket"""

import sys
import time

from store import open_store

store = open_store(sys.argv[1])
for name in store.names():
    r = store.read(name)
    on = r["owner"] if r["owner"] and r["expires"] > time.time() else "nobody (waiting to be picked up)"
    print(f"{name:9} is on: {on}")
    for h in r["history"][-3:]:
        why = "  (laptop went quiet)" if h["why"] == "lease expired" else ""
        print(f"            {time.strftime('%b %d %H:%M:%S', time.localtime(h['at']))}  started on {h['host']}{why}")
