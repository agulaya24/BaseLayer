"""A pair the tension check could not classify is not a consistent pair. A scan with a bad key used
to print "0 contradictions, N consistent". No API calls.
"""
import numpy as np
import pytest

import baselayer.api_client as api
import baselayer.detect_contradictions as dc
from tests.test_turn_extraction import env  # noqa: F401  (a temp corpus)


@pytest.fixture
def scan(env, monkeypatch):
    facts = [{"id": f"f{i}", "fact_text": f"fact {i}", "predicate": "values", "category": "c"}
             for i in range(3)]
    monkeypatch.setattr(dc, "get_db", env.get_db)
    monkeypatch.setattr(dc, "load_facts", lambda conn: facts)
    monkeypatch.setattr(dc, "embed_facts", lambda f: np.ones((3, 2), dtype=np.float32))
    return dc.run_scan


def test_a_scan_where_every_call_fails_is_an_error(scan, monkeypatch, capsys):
    def bad_key(**k):
        raise RuntimeError("401 invalid key")
    monkeypatch.setattr(api, "call_api", bad_key)
    with pytest.raises(SystemExit, match="no pair could be classified"):
        scan()
    out = capsys.readouterr().out
    assert "0 consistent" in out and "3 NOT CLASSIFIED" in out


def test_one_failed_pair_is_counted_apart(scan, monkeypatch, capsys):
    replies = iter([dc.NOT_CLASSIFIED, "CONSISTENT", "TENSION"])
    monkeypatch.setattr(dc, "classify_pair_haiku", lambda *a: {"verdict": next(replies)})
    scan()
    assert "1 tensions, 1 consistent, 1 NOT CLASSIFIED" in capsys.readouterr().out


def test_the_pair_search_in_blocks_finds_the_same_pairs():
    rng = np.random.default_rng(0)
    n = 1500                                        # spans two blocks of rows
    emb = rng.normal(size=(n, 4)).astype(np.float32)
    facts = [{"id": str(i), "predicate": "", "category": str(i)} for i in range(n)]
    got = {(int(c["fact_a"]["id"]), int(c["fact_b"]["id"]))
           for c in dc.find_candidate_pairs(facts, emb, threshold=0.65)}
    u = emb / np.linalg.norm(emb, axis=1, keepdims=True)
    i, j = np.triu_indices(n, k=1)
    sims = (u @ u.T)[i, j]
    pairs = {t: set(zip(i[sims >= t].tolist(), j[sims >= t].tolist())) for t in (0.6499, 0.6501)}
    assert pairs[0.6501] <= got <= pairs[0.6499] and len(got) > 1000
