"""Local end to end test for Audition Elf with fake marketplace agents. Exits by itself, code 0 on success.
Usage: python tests/run_local_audition_elf.py          (no judge, no key needed)
       python tests/run_local_audition_elf.py --judge  (uses the real ASI:One judge)"""

import asyncio
import os
import sys
import time
from pathlib import Path

JUDGE = "--judge" in sys.argv
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update({"AUDITION_ELF_SEED": "offline test audition elf", "SHELF_ELF_SEED": "offline test shelf elf",
                   "USE_MAILBOX": "false", "AUDITION_TIMEOUT": "6", "AUDITION_SETTLE": "2"})
if not JUDGE:
    os.environ["ASI_ONE_API_KEY"] = ""

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec  # noqa: E402

import audition_elf  # noqa: E402
import crewbase  # noqa: E402
from chat_utils import acknowledge, reply, text_of  # noqa: E402

got: dict[str, list[str]] = {}


def make(name, replies):
    """replies: list of (delay in seconds, text)"""
    a = Agent(name=name, seed=f"fake audition {name} seed")
    p = Protocol(spec=chat_protocol_spec)

    async def later(ctx, sender, delay, text):
        await asyncio.sleep(delay)
        await reply(ctx, sender, text)

    @p.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await acknowledge(ctx, sender, msg)
        got.setdefault(name, []).append(text_of(msg))
        for delay, text in replies:
            asyncio.create_task(later(ctx, sender, delay, text))

    @p.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender, msg):
        pass

    a.include(p)
    return a


TASK = "Write a headline about a reindeer strike"
good = make("good", [(0, "Working on it..."), (1, "Sleigh What? Reindeer Walk Off the Job, Demand Better Carrots"),
                     (9, "Late extra message that must be ignored")])
broken = make("broken", [(0, "Error: upstream model unavailable")])
silent = make("silent", [])
paid = make("paid", [(0, "SNOW PLOWS GO ROGUE")])
pricey = make("pricey", [(0, "should never be contacted")])
buyer = make("buyer", [])


NAMES = {"good": "Hal", "broken": "Bea", "silent": "Sid", "paid": "Pia", "pricey": "Max"}


def row(name, agent, price, extra=""):
    return {"id": name, "name": f"Headline {NAMES[name]}", "type": "agent", "price": price, "creator_label": f"@{NAMES[name].lower()}",
            "description": f"Writes a news headline for you. {extra}\nAddress: {agent.address}"}


crewbase.fetch_listings = lambda: crewbase.parse_catalog({"listings": [
    row("good", good, 0), row("broken", broken, 0), row("silent", silent, 0),
    row("paid", paid, 3, "Test prompt: snow plows"), row("pricey", pricey, 50, "Test prompt: anything")]})
elf = audition_elf.build()
state = {"step": 0, "start": time.monotonic()}


@buyer.on_interval(period=1.0)
async def drive(ctx: Context):
    if state["step"] == 0:
        await reply(ctx, elf.address, TASK + ", max 5 credits")
    state["step"] += 1
    if state["step"] < 18:  # long enough for the late message to arrive
        return
    out = "\n\n".join(got.get("buyer", []))
    print("\n" + out, flush=True)
    checks = {
        "winner's real answer delivered": "WINNER: Headline Hal" in out and "Better Carrots" in out,
        "silent agent reported": "Headline Sid by @sid: no answer" in out,
        "free agent got the task once, with no reply loop": got.get("good") == [TASK],
        "paid agent only got its sample": got.get("paid") == ["snow plows"],
        "over budget agent left alone": "pricey" not in got,
        "real judge used": not JUDGE or "/10" in out,
    }
    bad = [k for k, ok in checks.items() if not ok]
    print("\nALL CHECKS PASSED" if not bad else f"\nFAILED: {bad}\n{got}", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    bureau = Bureau(port=8102, endpoint=["http://127.0.0.1:8102/submit"])
    for a in (elf, good, broken, silent, paid, pricey, buyer):
        bureau.add(a)
    bureau.run()
