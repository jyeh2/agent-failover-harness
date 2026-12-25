import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audition_elf import Result, apply_scores, order, parse_task  # noqa: E402
from crewbase import Listing  # noqa: E402
from prober import Probe  # noqa: E402


def result(name, price, seconds=1.0):
    return Result(Listing(name, name, "", "agent", price, "x", 0, ""), Probe("p", 0.0, ["hi"], seconds))


def test_only_credits_count_as_budget():
    task, req = parse_task("Write a free cocoa slogan under 30 words, max 5 credits")
    assert task == "Write a free cocoa slogan under 30 words"
    assert req.budget == 5
    assert parse_task("Write a free cocoa slogan under 30 words")[1].budget is None


def test_quality_beats_price_and_price_breaks_ties():
    rs = [result("cheap", 0), result("good", 5), result("good but pricier", 9)]
    assert apply_scores('ok: [{"n":0,"score":3},{"n":1,"score":9,"why":"w"},{"n":2,"score":99}]', rs)
    assert rs[2].score == 10
    rs[2].score = 9
    assert [r.listing.name for r in order(rs)] == ["good", "good but pricier", "cheap"]


def test_bad_judge_output_is_rejected():
    rs = [result("a", 0), result("b", 0)]
    for raw in (None, "", "no json", '[{"n":0,"score":5}]', '[1,2]'):
        assert not apply_scores(raw, rs)
