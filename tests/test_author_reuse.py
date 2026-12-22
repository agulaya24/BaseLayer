"""author_from_package reuses layers and shards already in --outdir, so an interrupted run does
not pay twice. It matched them by file name only: after a re-distill the old claims were reused,
and a layer built from old shards was stamped with the NEW package's hash, so reading the stamp
gave a false answer. Reuse now requires the same package (for a shard, also the same model,
effort and prompt). No API calls.
"""
import json
import re
import sys
from types import SimpleNamespace as NS

import pytest

from baselayer.distillation import assemble as asm
from baselayer.distillation import author_from_package as afp
from tests.test_artifact_stamps import (  # noqa: F401  (author_env is a fixture)
    V, AuthorClient, _Stream, _tree, author_env)


def test_a_layer_from_another_package_is_not_reused(author_env):
    pkg = author_env.write_pkg("anchors.json", V)
    out = author_env.run(pkg)
    before = (out / "anchors.json").read_text(encoding="utf-8")
    new = asm.assemble([_tree(r, V, fids=("aaaaaaaa", "bbbbbbbb")) for r in ("r4", "r5", "r6")])
    pkg.write_text(json.dumps(new), encoding="utf-8")
    AuthorClient.calls = []
    with pytest.raises(SystemExit, match="another package"):
        author_env.run(pkg)
    assert AuthorClient.calls == []
    assert (out / "anchors.json").read_text(encoding="utf-8") == before


def test_reauthor_replaces_a_layer_from_another_package(author_env, monkeypatch):
    pkg = author_env.write_pkg("anchors.json", V)
    out = author_env.run(pkg)
    new = asm.assemble([_tree(r, V, fids=("aaaaaaaa", "bbbbbbbb")) for r in ("r4", "r5", "r6")])
    pkg.write_text(json.dumps(new), encoding="utf-8")
    monkeypatch.setenv("BASELAYER_REAUTHOR", "1")
    author_env.run(pkg)
    st = json.loads((out / "anchors.stamp.json").read_text(encoding="utf-8"))
    assert st["package_stamp_input_hash"] == new["stamp"]["input_hash"]


class ShardClient:
    """One claim per shard citing its first id; stops the run after `allow` calls."""
    calls, allow = 0, 99

    def __init__(self, *a, **k):
        self.messages = self

    def stream(self, **kw):
        if ShardClient.calls >= ShardClient.allow:
            raise KeyboardInterrupt()
        ShardClient.calls += 1
        own = sorted(set(re.findall(r"\[F-([0-9a-f]{8})\]", kw["messages"][0]["content"])))
        inp = {"layer": "anchors", "preamble": "", "claims": [
            {"id": "A1", "name": "X", "statement": "s", "active_when": "",
             "fact_ids": [own[0]], "contested": False}]}
        return _Stream(NS(content=[NS(type="tool_use", name="emit_layer", input=inp)],
                          stop_reason="tool_use", stop_details=None,
                          usage=NS(input_tokens=100, output_tokens=50)))


@pytest.fixture
def shards(author_env, monkeypatch, tmp_path):
    from tests.test_distill_payload import _big_tree
    monkeypatch.setattr("anthropic.Anthropic", ShardClient)
    ShardClient.calls, ShardClient.allow = 0, 99
    man = tmp_path / "anchors_pkg.json"

    def assemble(edit=None):
        tree = _big_tree()
        if edit:
            edit(tree)
        (tmp_path / "t.json").write_text(json.dumps(tree), encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["assemble.py", str(tmp_path / "t.json"), "--out",
                                          str(man), "--shard-token-budget", "3000"])
        asm.main()
        return len(json.load(open(man, encoding="utf-8"))["shards"])

    def interrupted_after_one():
        ShardClient.allow = 1
        with pytest.raises(KeyboardInterrupt):
            author_env.run(man)
        ShardClient.calls, ShardClient.allow = 0, 99
    return NS(assemble=assemble, man=man, run=author_env.run, stop_after_one=interrupted_after_one)


def test_an_interrupted_sharded_layer_resumes_without_paying_twice(shards):
    n = shards.assemble()
    shards.stop_after_one()
    out = shards.run(shards.man)
    assert ShardClient.calls == n - 1
    st = json.loads((out / "anchors.stamp.json").read_text(encoding="utf-8"))
    assert [bool(s.get("reused_from_earlier_run")) for s in st["shards"]] == [True] + [False] * (n - 1)
    ShardClient.calls = 0
    shards.run(shards.man)                               # finished: reused whole
    assert ShardClient.calls == 0


def test_a_shard_from_another_package_is_not_reused(shards):
    shards.assemble()
    shards.stop_after_one()

    def edit(tree):
        for t in tree["root"]["themes"]:
            t["statement"] = "Changed: " + t["statement"]
        for lf in tree["leaves"]:
            for t in lf["themes"]:
                t["statement"] = "Changed: " + t["statement"]
    shards.assemble(edit)
    with pytest.raises(SystemExit, match="different input_hash"):
        shards.run(shards.man)
    assert ShardClient.calls == 0


def test_a_shard_from_another_model_is_not_reused(shards):
    shards.assemble()
    shards.stop_after_one()
    with pytest.raises(SystemExit, match="different model"):
        shards.run(shards.man, extra=("--model", "claude-opus-5"))
    assert ShardClient.calls == 0
