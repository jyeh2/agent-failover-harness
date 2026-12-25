"""Moves all five elves mid-conversation, three ways, in practice mode. Nothing goes online.

  python demo_all.py
"""

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from demo import HERE, wait
from store import FolderStore

ELVES = ["shelf", "audition", "glue", "pitch", "watcher"]
A, B = ("agent1" + n.ljust(59, "q") for n in ("painter", "writer"))


def scenario(kind):
    with tempfile.TemporaryDirectory() as d:
        store, procs, log = FolderStore(d + "/store"), [], open(d + "/log", "w+")

        def launch(*args):
            procs.append(subprocess.Popen([sys.executable, str(HERE / "supervisor.py"), args[0], "--store", str(store.root),
                                           "--ttl", "6", *args[1:]], stdout=log, stderr=log,
                                          env={**os.environ, "HOST_ROLE": args[0], "DEMO_DIR": d}))
            return procs[-1]

        def say(elf, text):
            with open(store.root / "wire" / elf / "in.jsonl", "a") as f:
                f.write(json.dumps({"from": "buyer", "text": text}) + "\n")

        def heard(elf, want):
            out = store.root / "wire" / elf / "out.jsonl"
            texts = [json.loads(x)["text"] for x in out.read_text().splitlines()] if out.exists() else []
            return next((t for t in texts if want in t), None)

        def progress(elf):
            return store.read(elf)["progress"]

        try:
            laptop = launch("laptop", "--agent", "all")
            wait(lambda: all((store.root / "wire" / e).is_dir() for e in ELVES))
            # Finished before the move: must be remembered.
            say("shelf", "image agent")
            say("pitch", "We built six helpful elves for the marketplace")
            wait(lambda: heard("shelf", "Best matches") and heard("pitch", "from 1 note"))
            wait(lambda: not any(progress(e)["pending"] for e in ("shelf", "pitch")))
            # Still being answered at the move: must be answered afterwards.
            say("audition", "draw an image of a sled")
            say("glue", f"Make a card. Use {A} for the picture and {B} for the text")
            say("watcher", "report")
            say("pitch", "Also mention that it survives sleep")
            busy = ("audition", "glue", "watcher", "pitch")
            wait(lambda: all(progress(e)["pending"] for e in busy), 5)
            launch("cloud")
            if kind == "sleep":
                laptop.send_signal(signal.SIGUSR1)
            elif kind == "power loss":
                laptop.kill()
            else:
                kids = subprocess.run(["pgrep", "-P", str(laptop.pid), "-f", "elf_worker"],
                                      capture_output=True, text=True).stdout.split()
                assert len(kids) == 5, kids
                for k in kids:
                    os.kill(int(k), signal.SIGKILL)
            early = [e for e, w in zip(busy, ("WINNER", "RESULT", "Checked", "from 2 note")) if heard(e, w)]
            assert not early, f"answered before the move, so this proves nothing: {early}"
            if kind == "power loss":
                time.sleep(0.3)
                left = subprocess.run(["pgrep", "-g", str(os.getpgid(0)), "-f", "elf_worker"], capture_output=True, text=True)
                mine = [x for x in left.stdout.split() if d in Path(f"/proc/{x}/environ").read_text(errors="ignore")
                        and "HOST_ROLE=laptop" in Path(f"/proc/{x}/environ").read_text(errors="ignore")]
                assert not mine, f"elves outlived their supervisor: {mine}"
            say("shelf", "test 1")
            answers = {e: wait(lambda: heard(e, w)) for e, w in {
                "shelf": "PASS: ", "pitch": "from 2 note(s)",
                "audition": "WINNER", "glue": "RESULT", "watcher": "Checked 2 listing(s)"}.items()}
            assert "SKIPPED" not in answers["glue"], answers["glue"]
            wait(lambda: not any(progress(e)["pending"] for e in ELVES))
            for e in ELVES:
                hosts = [h["host"] for h in store.read(e)["history"]]
                assert hosts == (["laptop"] if kind == "worker crash" else ["laptop", "cloud"]), (e, hosts)
            show = {e: re.sub(r"agent1\w+", "agent1...", " ".join(t.split()))[-110:] for e, t in answers.items()}
            result = "PASS\n" + "\n".join(f"    {e:9} ...{t}" for e, t in show.items())
        except Exception as e:
            log.seek(0)
            result = f"FAIL {e!r}\n{log.read()[-3500:]}"
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
            for p in procs:
                p.wait(timeout=15)
        return f"--- {kind}: {result}"


if __name__ == "__main__":
    with ThreadPoolExecutor() as pool:
        out = list(pool.map(scenario, ["sleep", "power loss", "worker crash"]))
    print("\n".join(out))
    sys.exit(any("FAIL" in o.split("\n")[0] for o in out))
