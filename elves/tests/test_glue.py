import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from glue_elf import MAX_AGENTS, Step, fallback_plan, find_addresses, looks_failed, parse_plan  # noqa: E402

A, B, C = ("agent1" + ch * 59 for ch in "qwz")


def plan(*rows):
    return json.dumps([{"agent": a, "task": t, "uses": u} for a, t, u in rows])


def test_find_addresses_unique_in_order():
    assert find_addresses(f"Use {B} for text, {A}, then {B} again and ({C}).") == [B, A, C]
    assert find_addresses("make a card with agent1short") == []


def test_parse_plan_reads_valid_plans():
    raw = plan((1, "write", []), (0, "draw", [0]), (2, "translate", [0, 1]))
    want = [Step(1, "write", []), Step(0, "draw", [0]), Step(2, "translate", [0, 1])]
    assert parse_plan(raw, 3) == want
    assert parse_plan(f"```json\n{raw}\n```", 3) == want


@pytest.mark.parametrize("raw", [
    None, "", "no json here", "[{", "[]", "[1, 2]", '{"agent": 0}',
    plan((0, "a", []), (2, "b", [0])),   # unknown agent
    plan((0, "a", []), (-1, "b", [0])),  # unknown agent
    plan((0, "a", []), (1, "  ", [0])),  # empty task
    plan((0, "a", []), (1, "b", [1])),   # uses itself
    plan((0, "a", [1]), (1, "b", [])),   # uses a later step
    plan((0, "a", []), (0, "b", [0])),   # agent 1 left out
    plan((0, "a", []), *[(1, "b", [0])] * MAX_AGENTS),  # too many steps
])
def test_parse_plan_rejects_unusable(raw):
    assert parse_plan(raw, 2) is None


def test_fallback_plan_chains_agents_in_order():
    steps = fallback_plan(f"Make a holiday card. Use {A} for text, {B} for art, {C} for Spanish", 3)
    assert [s.agent for s in steps] == [0, 1, 2]
    assert [s.uses for s in steps] == [[], [0], [1]]
    for s in steps:
        assert "Make a holiday card" in s.task and "for Spanish" in s.task
        assert "agent1" not in s.task


@pytest.mark.parametrize("text", [
    "", "  \n", "Error: upstream model unavailable", "I'm sorry, I can't help with that.",
    "Rate limit exceeded, please try again later."])
def test_looks_failed(text):
    assert looks_failed(text)


@pytest.mark.parametrize("text", [
    "Trial and Error: a love story", "Happy holidays from the North Pole!", "https://example.com/card.png",
    "The sleigh was unavailable, so Santa took the bus.",
    "Error: the elf who lost the list. " + "Snow fell softly on the workshop roof. " * 10])
def test_ordinary_answers_do_not_look_failed(text):
    assert not looks_failed(text)
