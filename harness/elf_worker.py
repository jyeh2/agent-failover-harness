"""Runs one of the real elves from elves/ so it can be moved between hosts.

The elf's own code is unchanged. This wrapper saves what the elf keeps in memory (Shelf's shortlists,
Pitch's drafts, agents already contacted) and every message it hasn't finished answering. After a move or a crash
those messages are answered again from the start, so a user may see a progress message twice.

practice mode: a pretend marketplace and pretend AI, with messages passed through files. Nothing goes online.
live mode:     the elf's real Agentverse identity, marketplace and AI.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

OUT = os.fdopen(os.dup(1), "w")  # checkpoints only; the elves' own logging goes to stderr
os.dup2(2, 1)

sys.path.insert(0, str(os.environ.get("ELVES_DIR") or Path(__file__).resolve().parent.parent / "elves"))

# elf: (memory kept per user, set of background jobs, talks to other agents)
ELVES = {
    "shelf": ("shortlists", "tests", True),
    "audition": (None, "tasks", True),
    "glue": (None, "tasks", True),
    "pitch": ("projects", "jobs", False),
    "watcher": (None, "jobs", True),
}
HISTORY = 50  # messages of conversation kept for each elf
SECRET = re.compile(r"\b(?:sk[-_][A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,})")

PRETEND = {"agent1" + n.ljust(59, "q"): n for n in ("painter", "writer")}
PRETEND_SECONDS = 1.5


def find_in_closures(fn, wanted: set[str]) -> dict:
    """The elves keep their memory in variables inside build(). Follow the chat handler to them."""
    found, seen, todo = {}, set(), [fn]
    while todo:
        f = todo.pop()
        if id(f) in seen:
            continue
        seen.add(id(f))
        for name, cell in zip(f.__code__.co_freevars, f.__closure__ or ()):
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if name in wanted:
                found[name] = value
            elif hasattr(value, "__code__"):
                todo.append(value)
    if missing := wanted - found.keys():
        raise RuntimeError(f"the elf's code changed: can't find {sorted(missing)} to save")
    return found


class Service:
    def __init__(self, kind: str, job: dict):
        self.kind, self.config = kind, job["config"]
        self.conversation, p = job["conversation"], job["progress"]
        self.pending: list[dict] = p.get("pending", [])
        self.saved: dict = p.get("memory", {})  # per user, as of the last time they had nothing unanswered
        self.cursor: int = p.get("cursor", 0)  # practice mode: how much of the inbox has been read
        self.active: dict[str, int] = defaultdict(int)
        self.settling: set[asyncio.Task] = set()
        self.live = self.config["mode"] == "live"
        self._load(job["model"])
        memory, jobs, talks = ELVES[kind]
        names = {n for n in (memory, jobs, "prober" if talks else None) if n}
        state = find_in_closures(self.handler, names)
        self.memory, self.jobs, self.prober = state.get(memory), state.get(jobs, set()), state.get("prober")
        for user, value in self.saved.items():
            self.memory[user] = self._decode(value)
        if self.prober:
            self.prober._contacted.update(p.get("contacted", {}))

    def _load(self, model: str | None):
        module = f"{self.kind}_elf"
        if not self.live:
            # Set before the elves are imported, so practice can never use a real identity or key.
            os.environ.update({"USE_MAILBOX": "false", "ASI_ONE_API_KEY": "", f"{module.upper()}_SEED": f"practice {module}",
                               "AUDITION_SETTLE": "1", "GLUE_SETTLE": "1"})
        import config
        if self.live and not os.environ.get(f"{module.upper()}_SEED"):
            raise SystemExit(f"{module.upper()}_SEED is not set in .env. Going live on the default seed in config.py "
                             "would let anyone who has read the code impersonate this elf.")
        if model:
            config.ASI_ONE_MODEL = model
        self.model = config.ASI_ONE_MODEL
        import agent_base
        import chat_utils

        send = chat_utils.reply

        async def reply(ctx, to, text):
            self.note("assistant", to, text)
            await send(ctx, to, text)

        chat_utils.reply = reply
        make = agent_base.make_chat_protocol

        def make_chat_protocol():
            protocol = make()
            register = protocol.on_message

            def on_message(model, *args, **kwargs):
                def wrap(fn):
                    if model.__name__ != "ChatMessage":
                        return register(model, *args, **kwargs)(fn)
                    self.handler = fn

                    async def on_chat(ctx, sender, msg):
                        await self.receive(ctx, sender, msg)
                    return register(model, *args, **kwargs)(on_chat)
                return wrap

            protocol.on_message = on_message
            return protocol

        agent_base.make_chat_protocol = make_chat_protocol
        if not self.live:
            self._pretend(chat_utils)
        self.agent = importlib.import_module(module).build()

    def _pretend(self, chat_utils):
        import crewbase

        async def ask_llm(system, prompt, *args, **kwargs):
            if self.kind != "pitch":
                return None  # the other elves have a basic mode without AI
            await asyncio.sleep(PRETEND_SECONDS)
            notes = json.loads(prompt)["notes_oldest_first"].split("\n\n")
            return f"PRACTICE DRAFT from {len(notes)} note(s): " + " | ".join(notes)

        chat_utils.ask_llm = ask_llm
        listings = [crewbase.Listing(str(i), f"Image {n.title()}", f"Draws an image or writes. Test prompt: a red sled\n{a}",
                                     "agent", 0, "practice", 0, "") for i, (a, n) in enumerate(PRETEND.items())]
        crewbase.fetch_listings = lambda: listings
        if self.kind == "watcher":
            import watcher_elf

            def almanac(address, timeout=0):
                time.sleep(PRETEND_SECONDS)
                return {"status": "active", "protocols": [watcher_elf.CHAT_PROTOCOL_DIGEST],
                        "endpoints": [{"url": "https://agentverse.ai/v1/hosting/practice"}]}, ""
            watcher_elf.fetch_almanac_sync = almanac

    def _encode(self, value):
        if self.kind == "shelf":
            return [asdict(x) for x in value]
        return asdict(value) if self.kind == "pitch" else value

    def _decode(self, value):
        if self.kind == "shelf":
            import crewbase
            return [crewbase.Listing(**x) for x in value]
        if self.kind == "pitch":
            import pitch_elf
            return pitch_elf.Project(**value)
        return value

    def note(self, role: str, who: str, text: str):
        self.conversation.append({"role": role, "with": who, "content": SECRET.sub("[removed]", text)[:4000]})
        del self.conversation[:-HISTORY]
        self.checkpoint()

    def checkpoint(self):
        progress = {"pending": self.pending, "memory": self.saved, "cursor": self.cursor,
                    "contacted": self.prober._contacted if getattr(self, "prober", None) else {}}
        OUT.write(json.dumps({"progress": progress, "conversation": self.conversation,
                              "model": self.model, "done": False}) + "\n")
        OUT.flush()

    async def receive(self, ctx, sender: str, msg):
        from chat_utils import text_of
        text = text_of(msg)
        if not SECRET.search(text):  # never write someone's key to storage
            self.pending.append({"sender": sender, "message": msg.model_dump_json() if hasattr(msg, "model_dump_json")
                                 else msg.json()})
        self.note("user", sender, text)
        await self.answer(ctx, sender, msg, wait=False)

    async def answer(self, ctx, sender: str, msg, wait=True):
        """wait=False returns while the job it started is still running. The agent can't read its next message until
        then, and a job that asks other agents needs their replies to be read."""
        self.active[sender] += 1
        before = set(self.jobs)
        try:
            await self.handler(ctx, sender, msg)
        finally:
            settling = asyncio.create_task(self.settle(sender, set(self.jobs) - before))
            self.settling.add(settling)
            settling.add_done_callback(self.settling.discard)
            if wait:
                await settling

    async def settle(self, sender: str, started: set):
        if started:
            await asyncio.wait(started)
        self.active[sender] -= 1
        if not self.active[sender]:
            # Memory and messages settle together. Saving memory earlier would count a replayed message twice.
            self.pending = [p for p in self.pending if p["sender"] != sender]
            if self.memory is not None:
                if sender in self.memory:
                    self.saved[sender] = self._encode(self.memory[sender])
                else:
                    self.saved.pop(sender, None)
            self.checkpoint()

    async def resume(self, ctx):
        """Answer whatever the last host left unanswered: in order for each user, all users at once."""
        from uagents_core.contrib.protocols.chat import ChatMessage
        waiting = defaultdict(list)
        for p in self.pending:
            waiting[p["sender"]].append(ChatMessage.parse_raw(p["message"]))

        async def catch_up(sender, messages):
            self.active[sender] += 1  # settle only after the last one
            for m in messages[:-1]:
                await self.answer(ctx, sender, m)
            self.active[sender] -= 1
            await self.answer(ctx, sender, messages[-1])

        await asyncio.gather(*(catch_up(s, m) for s, m in waiting.items()))

    def run(self):
        self.checkpoint()
        if not self.live:
            asyncio.run(self.practice())
            return
        running = set()

        @self.agent.on_event("startup")
        async def start(ctx):
            task = asyncio.create_task(self.resume(ctx))
            running.add(task)
            task.add_done_callback(running.discard)

        self.agent.run()

    async def practice(self):
        from chat_utils import make_chat, text_of
        wire = Path(self.config["wire"]) / self.kind
        wire.mkdir(parents=True, exist_ok=True)
        inbox, outbox, tasks = wire / "in.jsonl", wire / "out.jsonl", set()

        def spawn(coroutine):
            task = asyncio.create_task(coroutine)
            tasks.add(task)
            task.add_done_callback(finished)

        def finished(task):
            tasks.discard(task)
            if not task.cancelled() and task.exception():
                logging.error("message failed", exc_info=task.exception())

        class Ctx:
            logger = logging.getLogger(self.kind)

            async def send(_, to, msg):
                if type(msg).__name__ != "ChatMessage":
                    return
                if to in PRETEND:
                    spawn(pretend_reply(to, text_of(msg)))
                    return
                with open(outbox, "a") as f:
                    f.write(json.dumps({"to": to, "text": text_of(msg)}) + "\n")

        ctx, incoming = Ctx(), asyncio.Queue()

        async def pretend_reply(address, text):
            await asyncio.sleep(PRETEND_SECONDS)
            incoming.put_nowait((address, make_chat(f"{PRETEND[address]} made: {text[:200]}")))

        async def read_in_turn():
            """Like a real uAgent: the next message isn't read until the handler for this one returns."""
            while True:
                sender, msg = await incoming.get()
                try:
                    await self.receive(ctx, sender, msg)
                except Exception:
                    logging.exception("message failed")

        spawn(self.resume(ctx))
        spawn(read_in_turn())
        while True:
            lines = inbox.read_text().splitlines(keepends=True) if inbox.exists() else []
            for line in lines[self.cursor:]:
                if not line.endswith("\n"):
                    break
                self.cursor += 1
                m = json.loads(line)
                incoming.put_nowait((m["from"], make_chat(m["text"])))
            await asyncio.sleep(0.1)


if __name__ == "__main__":
    Service(sys.argv[1], json.load(sys.stdin)).run()
