"""Sends one prompt to another agent and waits for its answer. Shared by Shelf Elf and Audition Elf.

Agents we contacted are remembered for a while, so a late or second answer from one is dropped
instead of being mistaken for a new user request. Without that, two bots could reply to each other forever.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from uagents import Context

from uagents_core.contrib.protocols.chat import ChatMessage

from chat_utils import image_url_of, reply, text_of

REMEMBER_SECONDS = 15 * 60
_PLACEHOLDER = re.compile(
    r"\b(working on|please wait|one moment|hang on|hold on|processing|generating|thinking|on it|just a (?:sec|moment)"
    r"|give me a (?:sec|moment|minute))\b", re.I)


def content_of(msg: ChatMessage) -> str:
    """Text plus any attached image link, so a picture is not lost when an agent sends both."""
    text, url = text_of(msg), image_url_of(msg)
    return f"{text}\n{url}".strip() if url and url not in text else text


@dataclass
class Probe:
    prompt: str
    started: float = field(default_factory=time.monotonic)
    parts: list[str] = field(default_factory=list)
    seconds: float = 0.0
    acked: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def answered(self) -> bool:
        """False while all we have is a "working on it" message, so slow agents get their full time."""
        return any(len(p) > 160 or "http" in p or not _PLACEHOLDER.search(p) for p in self.parts)

    @property
    def text(self) -> str:
        return "\n".join(self.parts)


class Prober:
    def __init__(self, memory: Path | None = None) -> None:
        """memory: file that remembers contacted agents across restarts, or late replies would look like new users."""
        self._open: dict[str, Probe] = {}
        self._contacted: dict[str, float] = {}  # address -> clock time
        self._memory = memory
        if memory and memory.exists():
            try:
                self._contacted = {str(k): float(v) for k, v in json.loads(memory.read_text()).items()}
            except (ValueError, AttributeError, TypeError):
                pass

    def _remember(self, address: str) -> None:
        now = time.time()
        self._contacted[address] = now
        self._contacted = {a: t for a, t in self._contacted.items() if now - t < REMEMBER_SECONDS}
        if self._memory:
            try:
                self._memory.write_text(json.dumps(self._contacted))
            except OSError:
                pass

    def busy(self, address: str) -> bool:
        return address in self._open

    async def ask(self, ctx: Context, address: str, prompt: str, timeout: float, settle: float = 0.0) -> Probe:
        """settle: after each message, wait this long for more, so "working on it" is not taken as the answer."""
        while address in self._open:  # one conversation per agent at a time, or answers would get mixed up
            await asyncio.sleep(0.2)
        probe = self._open[address] = Probe(prompt)
        deadline = probe.started + timeout
        self._remember(address)
        try:
            await reply(ctx, address, prompt)
            while (left := deadline - time.monotonic()) > 0:
                try:
                    await asyncio.wait_for(probe.changed.wait(), min(left, settle) if probe.answered else left)
                except asyncio.TimeoutError:
                    break
                probe.changed.clear()
        finally:
            del self._open[address]
            self._remember(address)
        return probe

    def took(self, sender: str, text: str) -> bool:
        """True if this message came from an agent we contacted, so it is not a user request."""
        if probe := self._open.get(sender):
            if text:
                probe.parts.append(text)
                probe.seconds = time.monotonic() - probe.started
                probe.changed.set()
            return True
        return time.time() - self._contacted.get(sender, 0.0) < REMEMBER_SECONDS

    def acked(self, sender: str) -> None:
        if probe := self._open.get(sender):
            probe.acked = True
