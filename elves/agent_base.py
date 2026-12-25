"""Builds a uAgent that is ready for Agentverse and ASI:One."""

from __future__ import annotations

from pathlib import Path

from uagents import Agent, Protocol
from uagents_core.contrib.protocols.chat import chat_protocol_spec

import config

READMES = Path(__file__).parent / "agent_readmes"


def make_agent(name: str, seed: str, port: int, readme: str, description: str) -> Agent:
    if config.USE_MAILBOX:
        # Normal mode: the agent runs on your laptop and connects to Agentverse through a mailbox,
        # so ASI:One users and other teams' agents can reach it.
        return Agent(
            name=name,
            seed=seed,
            port=port,
            mailbox=True,
            readme_path=str(READMES / readme),
            description=description,
            publish_agent_details=True,
        )
    # Offline test mode: a Bureau routes messages between local agents.
    return Agent(name=name, seed=seed)


def make_chat_protocol() -> Protocol:
    return Protocol(spec=chat_protocol_spec)
