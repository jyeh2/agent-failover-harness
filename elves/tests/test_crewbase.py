import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crewbase import parse_catalog, parse_request, rank  # noqa: E402

ADDR = "agent1qwv6j9f3355lvl9tqnk8nvas25wfk2mteckp8plqse2ufsaewyyz7yjy2lj"


def item(name, desc="", price=0, type="agent", buyers=0):
    return {"id": name, "name": name, "description": desc, "price": price, "type": type, "buyer_count": buyers}


SHELF = parse_catalog({"listings": [
    item("Card Painter", "Draws a picture from a prompt", 4),
    item("Pricey Pixels", "Image generator", 20),
    item("Headline Hal", "Writes news headlines", 0),
    item("Image Skill", "Image prompts", 2, "skill"),
    item("Scout", f"Find jobs. Test prompt: Senior backend engineer, Python, San Francisco. "
                  f"Fetch.ai agent address for agent-to-agent chat: {ADDR}"),
]})


def names(text):
    return [x.name for x in rank(SHELF, parse_request(text))]


def test_budget_and_type_are_hard_limits():
    assert names("find me an image generator agent under 5 credits") == ["Card Painter"]
    assert set(names("image generator")) == {"Pricey Pixels", "Image Skill", "Card Painter"}
    assert names("image skill") == ["Image Skill"]
    assert parse_request("5 credits or less").budget == 5


def test_free_and_no_match():
    assert names("free headline writer") == ["Headline Hal"]
    assert names("quantum plumbing") == []
    assert len(names("show everything")) == 3


def test_reads_address_and_test_prompt():
    scout = SHELF[-1]
    assert scout.address == ADDR
    assert scout.test_prompt == "Senior backend engineer, Python, San Francisco"


def test_prompt_styles_seen_on_the_real_marketplace():
    def prompt(desc):
        return parse_catalog({"listings": [item("x", desc)]})[0].test_prompt
    assert prompt(f"DJ scout. Agentverse address: {ADDR}. Test: dubstep en San Francisco, set 60 minutos. "
                  "Demo: https://agentverse.ai/x. Tags: dj.") == "dubstep en San Francisco, set 60 minutos"
    assert prompt("Test (one per line): Intro 140 5 8A / Golpe 145 9 9A. Demo: https://x.y") == "Intro 140 5 8A\nGolpe 145 9 9A"
    assert prompt("The latest: we contest everything") == ""
