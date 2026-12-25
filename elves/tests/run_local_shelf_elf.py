"""Offline end to end test for Shelf Elf: a buyer searches, then tests a live, a silent and an addressless listing.
Usage: python tests/run_local_shelf_elf.py   (exits by itself, code 0 on success)"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update({"SHELF_ELF_SEED": "offline test shelf elf",  # never the real address
                   "USE_MAILBOX": "false", "ASI_ONE_API_KEY": "", "SHELF_ELF_TEST_TIMEOUT": "4"})

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec  # noqa: E402

import crewbase  # noqa: E402
import shelf_elf  # noqa: E402
from chat_utils import acknowledge, reply, text_of  # noqa: E402


def make(name, on_text):
    a = Agent(name=name, seed=f"fake {name} seed")
    p = Protocol(spec=chat_protocol_spec)

    @p.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await acknowledge(ctx, sender, msg)
        await on_text(ctx, sender, text_of(msg))

    @p.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender, msg):
        pass

    a.include(p)
    return a


async def paint(ctx, sender, text):
    await reply(ctx, sender, f"Painted: {text}")


async def silent(ctx, sender, text):
    pass


heard = []


async def listen(ctx, sender, text):
    heard.append(text)
    print(f"\n=== BUYER RECEIVED ===\n{text}", flush=True)


painter, sleeper, buyer = make("painter", paint), make("sleeper", silent), make("buyer", listen)
crewbase.fetch_listings = lambda: crewbase.parse_catalog({"listings": [
    {"id": "1", "name": "Image Painter", "type": "agent", "price": 2,
     "description": f"Test prompt: a red sled\nAddress: {painter.address}"},
    {"id": "2", "name": "Image Sleeper", "type": "agent", "price": 3, "description": sleeper.address},
    {"id": "3", "name": "Image Pack", "type": "agent", "price": 4, "description": "Ten PNG files"},
]})
elf = shelf_elf.build()
script = ["hi", "image agent under 5 credits", "test 1", "test 2", "test 3", "test 9"]
EXPECT = ["I search the Crewbase", "Best matches out of 3", "PASS: Image Painter", "Painted: a red sled",
          "FAIL: Image Sleeper", "never answered", "Image Pack has no agent address", "Search first"]
start = time.monotonic()


@buyer.on_interval(period=1.0)
async def drive(ctx: Context):
    if script:
        await reply(ctx, elf.address, script.pop(0))
        return
    missing = [e for e in EXPECT if not any(e in h for h in heard)]
    if not missing or time.monotonic() - start > 30:
        print("\nALL CHECKS PASSED" if not missing else f"\nMISSING: {missing}", flush=True)
        os._exit(1 if missing else 0)


if __name__ == "__main__":
    bureau = Bureau(port=8101, endpoint=["http://127.0.0.1:8101/submit"])
    for a in (elf, painter, sleeper, buyer):
        bureau.add(a)
    bureau.run()
