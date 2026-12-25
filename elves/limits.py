"""Caps how much AI each person, and each elf overall, can use. Counts reset when the elf restarts."""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from contextvars import ContextVar

PER_PERSON_HOUR = int(os.environ.get("AI_REQUESTS_PER_PERSON_HOUR", "10"))
PER_DAY = int(os.environ.get("AI_REQUESTS_PER_DAY", "300"))  # for each elf

# False while handling a request that is over the limit. Background tasks started by the request inherit it.
ai_allowed: ContextVar[bool] = ContextVar("ai_allowed", default=True)

MESSAGES_PER_HOUR = int(os.environ.get("MESSAGES_PER_PERSON_HOUR", "60"))
_messages: dict[str, deque[float]] = defaultdict(deque)
_people: dict[str, deque[float]] = defaultdict(deque)
_today: deque[float] = deque()


def _recent(times: deque[float], seconds: float, now: float) -> int:
    while times and now - times[0] >= seconds:
        times.popleft()
    return len(times)


def use_ai(ctx, sender: str) -> bool:
    """Call once per request that may use AI. When it returns False, ask_llm does nothing for this request."""
    now = time.monotonic()
    person = _recent(_people[sender], 3600, now)
    total = _recent(_today, 86400, now)
    ok = person < PER_PERSON_HOUR and total < PER_DAY
    if ok:
        _people[sender].append(now)
        _today.append(now)
    ctx.logger.info(f"AI request from {sender[:16]}: {'ok' if ok else 'OVER LIMIT'} "
                    f"(person {person + ok}/{PER_PERSON_HOUR} this hour, elf {total + ok}/{PER_DAY} today)")
    ai_allowed.set(ok)
    return ok


def flooding(ctx, sender: str) -> bool:
    """Last line of defence against bots replying to each other: past this many messages, stop answering."""
    now = time.monotonic()
    count = _recent(_messages[sender], 3600, now) + 1
    _messages[sender].append(now)
    if count == MESSAGES_PER_HOUR + 1:
        ctx.logger.warning(f"Ignoring {sender}: more than {MESSAGES_PER_HOUR} messages in an hour")
    return count > MESSAGES_PER_HOUR
