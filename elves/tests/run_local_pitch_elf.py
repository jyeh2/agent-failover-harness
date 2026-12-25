"""Local end to end test for Pitch Elf. Needs ASI_ONE_API_KEY in .env. Usage: python tests/run_local_pitch_elf.py"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update({"PITCH_ELF_SEED": "offline test pitch elf", "USE_MAILBOX": "false"})

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec  # noqa: E402

import pitch_elf  # noqa: E402
from chat_utils import acknowledge, reply, text_of  # noqa: E402

HEADINGS = ["ONE LINER", "SUBMISSION", "BUILT AND BOUGHT", "DEMO SCRIPT", "HARD QUESTIONS", "STILL MISSING"]
SCRIPT = [
    "hi",
    "my key is sk_" + "a" * 40 + " and here are the notes for our project",
    "North Pole Exchange, a fictional holiday stock market game in ASI:One chat. We built 3 uAgents: Exchange (prices, "
    "trades), Game Master (news events), Commentator (announces rounds). Bought Headline Hal from @alice, writes the "
    "headlines. Demo: a judge joins and buys cocoa stock, then news hits and prices jump.",
    "We also bought Card Painter from @bob, it draws the event cards",
]
heard: list[tuple[float, str]] = []
state = {"sent": 0, "at": time.monotonic()}
buyer = Agent(name="buyer", seed="fake pitch buyer seed")
p = Protocol(spec=chat_protocol_spec)


@p.on_message(ChatMessage)
async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await acknowledge(ctx, sender, msg)
    if text_of(msg).startswith("Writing your pitch"):
        return
    heard.append((time.monotonic() - state["at"], text_of(msg)))


@p.on_message(ChatAcknowledgement)
async def on_ack(ctx, sender, msg):
    pass


buyer.include(p)
elf = pitch_elf.build()


@buyer.on_interval(period=1.0)
async def drive(ctx: Context):
    if len(heard) == state["sent"] and state["sent"] < len(SCRIPT):
        state["sent"] += 1
        state["at"] = time.monotonic()
        await reply(ctx, elf.address, SCRIPT[state["sent"] - 1])
        return
    if len(heard) < len(SCRIPT) and time.monotonic() - state["at"] < 115:
        return
    texts = [t for _, t in heard] + [""] * len(SCRIPT)
    for s, t in heard[2:]:
        print(f"\n=== {s:.0f}s ===\n{t}", flush=True)
    checks = {
        "help": texts[0].startswith("Send me rough notes"),
        "secret refused": "secret key" in texts[1],
        "all headings": all(h in texts[2] for h in HEADINGS),
        "creator credited": "alice" in texts[2],
        "revision adds the new purchase and keeps the old one": "bob" in texts[3] and "alice" in texts[3],
    }
    bad = [k for k, ok in checks.items() if not ok]
    print("\nALL CHECKS PASSED" if not bad else f"\nFAILED: {bad}", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    bureau = Bureau(port=8104, endpoint=["http://127.0.0.1:8104/submit"])
    bureau.add(elf)
    bureau.add(buyer)
    bureau.run()
