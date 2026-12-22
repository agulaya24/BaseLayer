"""`distill --resume-from` matches a checkpoint's leaves to this run's chunks by position. It used
to check nothing: after the facts changed, some were read by no leaf, others counted twice, and
the disposition figure still read 100%. It now refuses unless every reloaded leaf was written
from the chunk at its position, by the same layer, model and prompt. No API calls.
"""
import json
import sys

import pytest

from baselayer.distillation import distill
from tests.test_artifact_stamps import V, DistillClient, _make_db, no_network  # noqa: F401

FACTS = [("%08d-0000-4000-8000-000000000000" % i, "They keep habit number %d." % i, V)
         for i in range(1, 7)]


def _run(monkeypatch, db, tmp_path, *extra, layer="anchors", model="claude-haiku-4-5"):
    monkeypatch.setattr(sys, "argv", ["distill.py", "--db", str(db), "--out",
                                      str(tmp_path / "t.json"), "--model", model, "--max-facts",
                                      "2", "--layer", layer, *extra])
    DistillClient.calls = []
    distill.main()
    return json.load(open(tmp_path / "t.json", encoding="utf-8"))


def _checkpoint(monkeypatch, tmp_path, facts=FACTS):
    """One of three chunks done, as an interrupted run leaves it."""
    db = _make_db(tmp_path / "c", facts)
    ck = tmp_path / "ck.json"
    _run(monkeypatch, db, tmp_path, "--checkpoint", str(ck), "--limit-chunks", "1")
    return db, ck


def test_resume_reads_every_fact_once_and_pays_only_for_the_rest(no_network, monkeypatch,
                                                                tmp_path):
    db, ck = _checkpoint(monkeypatch, tmp_path)
    tree = _run(monkeypatch, db, tmp_path, "--resume-from", str(ck))
    assert len(DistillClient.calls) == 2
    read = [i for lf in tree["leaves"] for i in lf["_ids"]]
    assert sorted(read) == sorted(f[0][:8] for f in FACTS)


def test_resume_is_refused_when_the_facts_changed(no_network, monkeypatch, tmp_path):
    _db, ck = _checkpoint(monkeypatch, tmp_path, FACTS[1:])
    db = _make_db(tmp_path / "grown", FACTS)              # one fact earlier in the order
    with pytest.raises(SystemExit, match="other facts"):
        _run(monkeypatch, db, tmp_path, "--resume-from", str(ck))
    assert DistillClient.calls == []


@pytest.mark.parametrize("kw", [{"layer": "core"}, {"model": "claude-sonnet-5"}])
def test_resume_is_refused_for_another_layer_or_model(no_network, monkeypatch, tmp_path, kw):
    db, ck = _checkpoint(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="does not belong to this run"):
        _run(monkeypatch, db, tmp_path, "--resume-from", str(ck), **kw)
    assert DistillClient.calls == []


def test_a_mistyped_checkpoint_path_is_refused_not_restarted(no_network, monkeypatch, tmp_path):
    db, _ck = _checkpoint(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="cannot be read"):
        _run(monkeypatch, db, tmp_path, "--resume-from", str(tmp_path / "ckk.json"))
    assert DistillClient.calls == []


def test_a_stop_while_writing_the_checkpoint_keeps_the_last_one(no_network, monkeypatch, tmp_path):
    """The checkpoint is the only copy of every paid leaf."""
    db = _make_db(tmp_path / "c", FACTS)
    ck = tmp_path / "ck.json"
    real, n = json.dump, {"i": 0}

    def dump(obj, fh, **k):
        if isinstance(obj, dict) and set(obj) == {"leaves", "stats"}:
            n["i"] += 1
            if n["i"] == 2:
                fh.write('{"leaves": [')
                raise KeyboardInterrupt()
        return real(obj, fh, **k)
    monkeypatch.setattr(distill.json, "dump", dump)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, db, tmp_path, "--checkpoint", str(ck))
    assert len(json.load(open(ck, encoding="utf-8"))["leaves"]) == 1
