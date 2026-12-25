"""Checks the wrapper over real uAgents messaging, with throwaway identities.
Messages stay on this machine, but uAgents also lists the two throwaway agents in the public Almanac.
An unanswered message and one saved note come from "the last host"; then a buyer sends another message.

  python test_messaging.py
"""

import json
import os
import threading
import time

os.environ.update({"USE_MAILBOX": "false", "ASI_ONE_API_KEY": "", "PITCH_ELF_SEED": "throwaway pitch elf for a local test"})

from elf_worker import Service  # noqa: E402  (also puts elves on the path)
from uagents import Agent, Bureau, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec  # noqa: E402

import chat_utils  # noqa: E402
from chat_utils import make_chat, text_of  # noqa: E402

heard = []
buyer, chat = Agent(name="buyer", seed="throwaway buyer for a local test"), Protocol(spec=chat_protocol_spec)
chat.on_message(ChatAcknowledgement)(lambda ctx, sender, msg: _nothing())


async def _nothing():
    pass


@chat.on_message(ChatMessage)
async def listen(ctx, sender, msg):
    heard.append(text_of(msg))
    if len(heard) == 2:
        await ctx.send(sender, make_chat("The third note is about surviving sleep mode"))


async def pretend_ai(system, prompt, *args, **kwargs):
    return f"{len(json.loads(prompt)['notes_oldest_first'].split(chr(10) * 2))} notes"


buyer.include(chat)
chat_utils.ask_llm = pretend_ai
service = Service("pitch", {"model": None, "config": {"mode": "live"}, "conversation": [], "progress": {
    "memory": {buyer.address: {"notes": ["first"], "draft": "old"}}, "pending": [{"sender": buyer.address, "message": make_chat("The second note arrived before the move").json()}]}})
bureau = Bureau(port=8102, endpoint=["http://127.0.0.1:8102/submit"])
bureau.add(service.agent)
bureau.add(buyer)
service.agent.run = bureau.run


def finish():
    end = time.time() + 30
    while time.time() < end and (len(heard) < 4 or service.pending):
        time.sleep(0.1)
    ok = (len(heard) == 4 and "2 notes" in heard[1] and "3 notes" in heard[3] and not service.pending
          and len(service.saved[buyer.address]["notes"]) == 3)
    os.write(2, f"messaging: {'PASS' if ok else f'FAIL {heard} {service.saved} {service.pending}'}\n".encode())
    os._exit(not ok)


threading.Thread(target=finish, daemon=True).start()
service.run()
