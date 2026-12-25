import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pitch_elf import _SECRET, clean_addresses  # noqa: E402

GOOD = "agent1qwv6j9f3355lvl9tqnk8nvas25wfk2mteckp8plqse2ufsaewyyz7yjy2lj"


def test_garbled_addresses_never_reach_the_submission():
    bad = GOOD[:-3] + "abc"
    assert clean_addresses(f"Ours: {GOOD}. Theirs: {bad}", [GOOD]) == f"Ours: {GOOD}. Theirs: [FILL IN: agent address]"


def test_secrets_are_spotted():
    assert _SECRET.search("key is sk_" + "a" * 40)
    assert not _SECRET.search(f"Our agent is {GOOD} and we like skiing")
