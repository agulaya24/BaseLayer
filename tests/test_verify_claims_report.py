"""`baselayer verify` and MCP verify_claims. A layer where one claim of three cites anything read
"PASS: All checks passed"; three cited facts that do not exist fell inside a 10% tolerance; and
auditing one claim deleted every other claim's links. No model calls.
"""
import pytest

import baselayer.verify_provenance as vp
from tests.test_turn_extraction import env  # noqa: F401  (a temp corpus)

ONE_OF_THREE = """## Injectable Block

**A1. PLAIN WORDS**
They say the thing plainly every time.
provenance: [F-f1]

**A2. PROOF FIRST**
They ask for the number before the story.

**A3. SLOW YES**
They wait a day before they agree to anything.
"""


@pytest.fixture
def layer(env, monkeypatch, tmp_path):
    f = tmp_path / "anchors.md"
    monkeypatch.setattr(vp, "get_db", env.get_db)
    monkeypatch.setattr(vp, "LAYER_FILES", {"ANCHORS": f})
    c = env.get_db()
    c.execute("INSERT INTO memory_facts (id, fact_text) VALUES ('f1', 'x')")
    c.commit()
    c.close()
    return f


def test_uncited_claims_are_counted_and_the_verdict_is_only_about_the_others(layer):
    layer.write_text(ONE_OF_THREE, encoding="utf-8")
    s = vp.run_verification("ANCHORS")
    assert (s["claims_cited"], s["claims_total"]) == (1, 3)
    s.update(failed=0, warned=0, results=[])                    # every check that ran passed
    out = vp.format_claim_results(s)
    assert "1 of 3 claims cite facts" in out and "All checks passed" not in out


def test_a_layer_with_no_citations_is_not_verified(layer):
    layer.write_text(ONE_OF_THREE.replace("provenance: [F-f1]\n", ""), encoding="utf-8")
    assert "NOT VERIFIED" in vp.format_claim_results(vp.run_verification("ANCHORS"))


def _summary(kind):
    return {"total": 40, "passed": 37, "failed": 3, "warned": 0, "claims_total": 5,
            "claims_cited": 5, "by_type": {}, "results": [
                {"claim_id": "A1", "verification_type": kind, "result": 0, "evidence": "x"}] * 3}


def test_a_missing_fact_is_never_within_tolerance():
    out = vp.format_claim_results(_summary("existence"))
    assert "PASS" not in out and "3 cited fact(s) are missing" in out
    assert "PASS (minor)" in vp.format_claim_results(_summary("recurrence"))   # as before


def test_auditing_one_claim_leaves_the_other_claims_links(env):
    c = env.get_db()

    def e(cid):
        return {"claim_id": cid, "claim_text": "x", "fact_ids": ["f1"], "rank": 1}
    vp._store_vector_provenance(c, "ANCHORS", [e("A1"), e("A2")])
    vp._store_vector_provenance(c, "ANCHORS", [e("A1")], claim_ids={"A1"})

    def ids():
        return sorted(r[0] for r in c.execute("SELECT claim_id FROM layer_claim_provenance"))
    assert ids() == ["A1", "A2"]
    vp._store_vector_provenance(c, "ANCHORS", [e("A3")])                       # the whole layer
    assert ids() == ["A3"]
    c.close()
