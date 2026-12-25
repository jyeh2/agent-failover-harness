"""Settings for the five elves. Everything can be set with environment variables or a .env file next to this one."""

from __future__ import annotations

import os
from pathlib import Path

from uagents.crypto import Identity

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


# A seed decides an agent's permanent address, and anyone who knows it can impersonate the agent.
# These defaults are public. The harness refuses to run an elf live until its own seed is set in .env.
SHELF_ELF_SEED = _env("SHELF_ELF_SEED", "public default shelf elf")
AUDITION_ELF_SEED = _env("AUDITION_ELF_SEED", "public default audition elf")
GLUE_ELF_SEED = _env("GLUE_ELF_SEED", "public default glue elf")
PITCH_ELF_SEED = _env("PITCH_ELF_SEED", "public default pitch elf")
WATCHER_ELF_SEED = _env("WATCHER_ELF_SEED", "public default watcher elf")

SHELF_ELF_PORT = int(_env("SHELF_ELF_PORT", "8004"))
AUDITION_ELF_PORT = int(_env("AUDITION_ELF_PORT", "8005"))
GLUE_ELF_PORT = int(_env("GLUE_ELF_PORT", "8006"))
PITCH_ELF_PORT = int(_env("PITCH_ELF_PORT", "8007"))
WATCHER_ELF_PORT = int(_env("WATCHER_ELF_PORT", "8008"))


def address_from_seed(seed: str) -> str:
    return Identity.from_seed(seed, 0).address


SHELF_ELF_ADDRESS = address_from_seed(SHELF_ELF_SEED)
AUDITION_ELF_ADDRESS = address_from_seed(AUDITION_ELF_SEED)
GLUE_ELF_ADDRESS = address_from_seed(GLUE_ELF_SEED)
PITCH_ELF_ADDRESS = address_from_seed(PITCH_ELF_SEED)
WATCHER_ELF_ADDRESS = address_from_seed(WATCHER_ELF_SEED)

# Without a key, Shelf, Audition and Glue use a basic mode and Pitch can't write.
ASI_ONE_API_KEY = _env("ASI_ONE_API_KEY")
ASI_ONE_BASE_URL = _env("ASI_ONE_BASE_URL", "https://api.asi1.ai/v1")
ASI_ONE_MODEL = _env("ASI_ONE_MODEL", "asi1")

# "false" keeps an elf off Agentverse, for the offline tests.
USE_MAILBOX = _env("USE_MAILBOX", "true").lower() != "false"


def memory_file(elf: str) -> Path | None:
    return Path(__file__).parent / f".contacted_{elf}.json" if USE_MAILBOX else None
