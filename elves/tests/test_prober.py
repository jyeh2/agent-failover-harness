import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prober import REMEMBER_SECONDS, Probe, Prober  # noqa: E402


def test_placeholder_is_not_an_answer():
    assert not Probe("p", parts=["Working on it..."]).answered
    assert not Probe("p", parts=["Generating your image, please wait"]).answered
    assert Probe("p", parts=["Working on it...", "Here is your poem"]).answered
    assert Probe("p", parts=["Done generating: https://x.y/a.png"]).answered
    assert not Probe("p").answered


def test_contacted_agents_are_remembered_after_a_restart(tmp_path):
    memory = tmp_path / "contacted.json"
    Prober(memory)._remember("agent1scout")
    after_restart = Prober(memory)
    assert after_restart.took("agent1scout", "a late reply")
    assert not after_restart.took("agent1someone", "a real request")
    memory.write_text('{"agent1scout": 5}')  # contacted long ago
    assert not Prober(memory).took("agent1scout", "hi")
    memory.write_text("broken")
    assert not Prober(memory).took("agent1scout", "hi")
