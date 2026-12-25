"""Talk to an elf in practice mode:  python chat.py --store DIR shelf "image agent" """

import argparse
import json
import time
from pathlib import Path

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--store", required=True)
p.add_argument("--as", dest="who", default="me")
p.add_argument("--quiet", type=float, default=6, help="stop after this many seconds without a new reply")
p.add_argument("elf")
p.add_argument("text")
a = p.parse_args()

wire = Path(a.store) / "wire" / a.elf
wire.mkdir(parents=True, exist_ok=True)
out = wire / "out.jsonl"
seen = len(out.read_text().splitlines()) if out.exists() else 0
with open(wire / "in.jsonl", "a") as f:
    f.write(json.dumps({"from": a.who, "text": a.text}) + "\n")
last = time.time()
while time.time() - last < a.quiet:
    lines = out.read_text().splitlines() if out.exists() else []
    for line in lines[seen:]:
        m = json.loads(line)
        if m["to"] == a.who:
            print(f"{a.elf}> {m['text']}\n", flush=True)
            last = time.time()
    seen = len(lines)
    time.sleep(0.1)
