"""Watcher Elf as a resumable job: checks one marketplace listing per step and reports a checkpoint after each.

Uses the real checks in elves/watcher_elf.py. It only reads public records and never messages agents.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "elves"))
import crewbase
import watcher_elf


def emit(progress, conversation, done=False):
    print(json.dumps({"progress": progress, "conversation": conversation, "done": done}), flush=True)


async def main():
    job = json.load(sys.stdin)
    progress, conversation = job["progress"], job["conversation"]
    if not progress:
        # The list is saved too, so a resumed run checks the same listings even if the catalog changes.
        found = [x for x in crewbase.fetch_listings() if x.address][:job["config"]["limit"]]
        progress = {"step": 0, "results": [],
                    "targets": [[x.address, x.name, x.creator, x.price_text] for x in found]}
        emit(progress, conversation)
    state = watcher_elf.WatcherState()
    while progress["step"] < len(progress["targets"]):
        health = await state.check_address(*progress["targets"][progress["step"]])
        progress["results"].append({"address": health.address, "verdict": health.verdict, "line": health.short_line()})
        progress["step"] += 1
        emit(progress, conversation)
    count = {v: sum(r["verdict"] == v for r in progress["results"]) for v in ("OK", "CAUTION", "AVOID")}
    conversation.append({"role": "assistant", "content":
                         f"Checked {progress['step']}: {count['OK']} OK, {count['CAUTION']} check live, {count['AVOID']} avoid."})
    emit(progress, conversation, done=True)


asyncio.run(main())
