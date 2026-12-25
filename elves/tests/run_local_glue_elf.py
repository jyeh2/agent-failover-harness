"""Local end to end test for Glue Elf with fake marketplace agents. Exits by itself, code 0 on success.
Usage: python tests/run_local_glue_elf.py          (no model, no key needed)
       python tests/run_local_glue_elf.py --judge  (uses the real ASI:One model)"""

import asyncio
import os
import re
import sys
import time
from pathlib import Path
from uuid import uuid4

JUDGE = "--judge" in sys.argv
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update({"GLUE_ELF_SEED": "offline test glue elf", "AUDITION_ELF_SEED": "offline test audition elf",
                   "SHELF_ELF_SEED": "offline test shelf elf", "USE_MAILBOX": "false",
                   "GLUE_TIMEOUT": "4", "GLUE_SETTLE": "1.5"})
if not JUDGE:
    os.environ["ASI_ONE_API_KEY"] = ""

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import (  # noqa: E402
    ChatAcknowledgement, ChatMessage, Resource, ResourceContent, chat_protocol_spec)

import crewbase  # noqa: E402
import glue_elf  # noqa: E402
from chat_utils import acknowledge, make_chat, text_of  # noqa: E402

got: dict[str, list[str]] = {}
sent_late: list[str] = []
IMAGE = "https://example.com/pictures/snowman-4417.png"
POEM = "Blitzenbaum the reindeer wishes you a warm and merry winter"
SPANISH = "Blitzenbaum el reno te desea un invierno feliz"
BLESSING = "May your cocoa never go cold"
LATE = "One more thing: thanks for calling me"


def make(name, *calls):
    """calls: one list of (delay in seconds, text, image link or None) per call. The last one repeats."""
    a = Agent(name=name, seed=f"fake glue {name} seed")
    p = Protocol(spec=chat_protocol_spec)

    async def later(ctx, sender, delay, text, image):
        await asyncio.sleep(delay)
        msg = make_chat(text)
        if image:
            msg.content.append(ResourceContent(type="resource", resource_id=uuid4(),
                                               resource=Resource(uri=image, metadata={"mime_type": "image/png"})))
        await ctx.send(sender, msg)
        if text == LATE:
            sent_late.append(name)

    @p.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await acknowledge(ctx, sender, msg)
        got.setdefault(name, []).append(text_of(msg))
        for call in calls[min(len(got[name]), len(calls)) - 1:][:1]:
            for step in call:
                asyncio.create_task(later(ctx, sender, *step))

    @p.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender, msg):
        pass

    a.include(p)
    return a


# The writer's late message lands while the chain is running, the painter's after the final answer.
writer = make("writer", [(0, "Working on it...", None), (0.7, POEM, None), (6, LATE, None)])
silent = make("silent")
translator = make("translator", [(0, SPANISH, None)])
flaky = make("flaky", [(0, "Error: upstream model unavailable", None)], [(0, BLESSING, None)])
painter = make("painter", [(0, "Here is your picture", IMAGE), (5, LATE, None)])
buyer = make("buyer")

NAMES = {"writer": "Studio Ada", "silent": "Studio Dov", "translator": "Studio Kim", "flaky": "Studio Lou",
         "painter": "Studio Pat"}
DOES = {"writer": "Writes short poems.", "silent": "Checks spelling.", "translator": "Translates text into Spanish.",
        "flaky": "Writes one line blessings.", "painter": "Draws a picture from a description."}
CAST = {"writer": writer, "silent": silent, "translator": translator, "flaky": flaky, "painter": painter}


def by(name):
    return f"@{name[::-1]}"


crewbase.fetch_listings = lambda: crewbase.parse_catalog({"listings": [
    {"id": n, "name": NAMES[n], "type": "agent", "price": 0, "creator_label": by(n),
     "description": f"{DOES[n]}\nAddress: {a.address}"} for n, a in CAST.items()]})
elf = glue_elf.build()
GOAL = (f"Make a holiday card. Use {writer.address} to write a poem, {silent.address} to check the poem's spelling, "
        f"{translator.address} to translate the poem into Spanish, {flaky.address} to add a blessing, "
        f"and {painter.address} to draw a picture for the card.")
state = {"sent": False, "start": time.monotonic(), "done": 0.0}


def heading(text, word):
    m = re.search(rf"^\W*{word}\b", text, re.M)
    return m.start() if m else -1


def final_message():
    return next((m for m in got.get("buyer", []) if min(heading(m, w) for w in ("RESULT", "STEPS", "CREDITS")) >= 0), "")


def check(final):
    r, s, c = (heading(final, w) for w in ("RESULT", "STEPS", "CREDITS"))
    ordered = 0 <= r < s < c
    result, steps, credits = (final[r:s], final[s:c], final[c:]) if ordered else ("", "", "")
    line = {n: next((x for x in steps.splitlines() if NAMES[n] in x), "") for n in CAST}
    outputs = {"writer": POEM, "translator": SPANISH, "flaky": BLESSING, "painter": IMAGE}
    inbox = got.get("buyer", [])
    checks = {
        "RESULT, STEPS, CREDITS in order": ordered,
        "silent agent SKIPPED": "SKIPPED" in line["silent"],
        "flaky agent OK after retry": "OK after retry" in line["flaky"],
        "other agents plain OK": all(re.search(r"\bOK\b", line[n]) and "retry" not in line[n]
                                     for n in ("writer", "translator", "painter")),
        "every step line has seconds": all(re.search(r"\d\s*s", x) for x in line.values()),
        "credits name exactly the agents that worked": all(
            (f"{NAMES[n]} by {by(n)}" in credits) == (n != "silent") for n in CAST)
            and NAMES["silent"] not in credits and by("silent") not in credits,
        "RESULT holds a real agent output": any(x in result for x in outputs.values()),
        "each agent called once, failing ones twice, no reply to late messages":
            {n: len(got.get(n, [])) for n in CAST}
            == {"writer": 1, "silent": 2, "translator": 1, "flaky": 2, "painter": 1},
        "late messages were really sent": sorted(sent_late) == ["painter", "writer"],
        "asker got a plan first and nothing after the final message": len(inbox) >= 2 and inbox[-1] == final,
    }
    # Without a model the plan is fixed: a chain in the order given. A model may wire or word it differently.
    exact = {
        "writer's text reached the translator, past the skipped agent": POEM in got.get("translator", [""])[0],
        "image link in RESULT": IMAGE in result,
        "no addresses leaked into agent inputs": not any("agent1" in m for n in CAST for m in got.get(n, [])),
    }
    if JUDGE:
        for k, ok in exact.items():
            print(f"note, not a check with a model: {k}: {ok}", flush=True)
    else:
        checks.update(exact)
    return [k for k, ok in checks.items() if not ok]


@buyer.on_interval(period=1.0)
async def drive(ctx: Context):
    if not state["sent"]:
        state["sent"] = True
        await ctx.send(elf.address, make_chat(GOAL))
        return
    now, final = time.monotonic(), final_message()
    if final and not state["done"]:
        state["done"] = now
    if not (state["done"] and now - state["done"] > 8) and now - state["start"] < (200 if JUDGE else 60):
        return  # waits past the final answer so the late message can arrive
    print("\n" + "\n\n---\n\n".join(got.get("buyer", [])), flush=True)
    bad = check(final)
    print("\nALL CHECKS PASSED" if not bad else f"\nFAILED: {bad}\n{got}", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    bureau = Bureau(port=8103, endpoint=["http://127.0.0.1:8103/submit"])
    for a in (elf, *CAST.values(), buyer):
        bureau.add(a)
    bureau.run()
