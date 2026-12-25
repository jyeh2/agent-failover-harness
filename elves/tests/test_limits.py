import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chat_utils  # noqa: E402
import limits  # noqa: E402

CTX = SimpleNamespace(logger=logging.getLogger("t"))


def test_person_and_daily_limits(monkeypatch):
    monkeypatch.setattr(limits, "PER_PERSON_HOUR", 2)
    monkeypatch.setattr(limits, "PER_DAY", 3)
    limits._people.clear(), limits._today.clear()
    clock = [1000.0]
    monkeypatch.setattr(limits.time, "monotonic", lambda: clock[0])
    assert [limits.use_ai(CTX, "a") for _ in range(3)] == [True, True, False]
    assert [limits.use_ai(CTX, "b") for _ in range(2)] == [True, False]  # daily total reached
    clock[0] += 3601
    assert not limits.use_ai(CTX, "a")  # new hour, same day
    clock[0] += 86400
    assert limits.use_ai(CTX, "a")


def test_over_limit_blocks_ai_inside_background_tasks(monkeypatch):
    monkeypatch.setattr(chat_utils.config, "ASI_ONE_API_KEY", "x")
    called = []
    monkeypatch.setattr(chat_utils.asyncio, "to_thread", lambda f: called.append(1) or asyncio.sleep(0, "hi"))

    async def go(ok):
        limits.ai_allowed.set(ok)
        return await asyncio.create_task(chat_utils.ask_llm("s", "p"))

    assert asyncio.run(go(False)) is None and not called
    assert asyncio.run(go(True)) == "hi"
