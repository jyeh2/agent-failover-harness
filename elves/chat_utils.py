"""Helpers for the Agent Chat Protocol, which ASI:One and other teams' agents speak."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from uuid import uuid4

from uagents import Context
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    ResourceContent,
    TextContent,
)

import config
from limits import ai_allowed

_URL = re.compile(r"https?://\S+")


def make_chat(text: str) -> ChatMessage:
    return ChatMessage(
        timestamp=datetime.now(timezone.utc),
        msg_id=uuid4(),
        content=[TextContent(type="text", text=text)],
    )


def text_of(msg: ChatMessage) -> str:
    parts = [c.text for c in msg.content if isinstance(c, TextContent)]
    return "\n".join(parts).strip()


def image_url_of(msg: ChatMessage) -> str:
    """Bought image agents may send a resource or just a link in text. Accept either."""
    for c in msg.content:
        if isinstance(c, ResourceContent):
            resources = c.resource if isinstance(c.resource, list) else [c.resource]
            for r in resources:
                uri = getattr(r, "uri", "")
                if uri:
                    return uri
    found = _URL.search(text_of(msg))
    return found.group(0).rstrip(").,") if found else ""


async def acknowledge(ctx: Context, sender: str, msg: ChatMessage) -> None:
    await ctx.send(
        sender,
        ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id),
    )


async def reply(ctx: Context, to: str, text: str) -> None:
    await ctx.send(to, make_chat(text))


async def ask_llm(system: str, prompt: str, max_tokens: int = 300, timeout: float = 15) -> str | None:
    """Call the ASI:One model. Returns None when there is no key or the call fails,
    so every caller must have a fallback."""
    if not config.ASI_ONE_API_KEY or not ai_allowed.get():
        return None
    try:
        from openai import OpenAI
    except ImportError:
        return None

    def _call() -> str:
        client = OpenAI(api_key=config.ASI_ONE_API_KEY, base_url=config.ASI_ONE_BASE_URL, timeout=timeout - 3)
        resp = client.chat.completions.create(
            model=config.ASI_ONE_MODEL,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            temperature=0.9,
        )
        return (resp.choices[0].message.content or "").strip()

    try:
        return await asyncio.wait_for(asyncio.to_thread(_call), timeout=timeout)
    except Exception:
        return None
