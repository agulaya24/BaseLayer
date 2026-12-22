"""The static path reads at most 15 facts per category. It must say so when that cuts facts."""
from baselayer.author_layers import cap_by_category


def test_the_cap_says_what_it_cut(capsys):
    facts = [{"category": "work"}] * 40 + [{"category": "food"}] * 3
    assert len(cap_by_category(facts, 15)) == 18
    out = capsys.readouterr().out
    assert "18 of 43 facts" in out and "work 15 of 40" in out and "food" not in out


def test_nothing_is_said_when_nothing_was_cut(capsys):
    assert len(cap_by_category([{"category": "work"}] * 15, 15)) == 15
    assert capsys.readouterr().out == ""
