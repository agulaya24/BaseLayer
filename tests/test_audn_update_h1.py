"""
H1 (code review 2026-11-10): AUDN UPDATE.

Two defects, on all three stores that act on an UPDATE (turn path `store_turn_facts`,
legacy sequential `process_conversation`, legacy batch `_process_legacy_result`):

1. Text. On the turn path the stored text was the AUDN model's `updated_fact`, an
   unchecked rewrite, while the row kept the candidate's `evidence_spans`, `predicate` and
   `object_text`. The candidate had passed the own-words gate; the rewrite never did. The
   turn path must store the gated candidate text, and embed that same text.
2. Predicate. The superseded fact was the nearest hit with no predicate check. Standing
   rule: "AUDN must not supersede across a predicate change." An UPDATE whose target
   carries a different predicate is stored as an ADD: the new fact is live, the old fact
   stays live, and the conversion is counted. Both predicates absent is not a change
   (pre-D-056 facts; the extraction schemas require a predicate on both paths); one absent
   and one present is a change.

Real SQLite and chromadb in tmp_path, a fake embedding model, no API or model calls.
"""

import json
import sqlite3
from collections import Counter
from types import SimpleNamespace

import pytest

chromadb = pytest.importorskip("chromadb")

import baselayer.extract_facts as ef  # noqa: E402
from baselayer.init_database import init_database  # noqa: E402

V = "turn-contract/1"
STAMP = {"turn_contract_version": V, "extraction_model": "m", "extraction_prompt_hash": "h",
         "git_commit": "g", "code_path": "src/baselayer/extract_facts.py"}

OLD = "user decided to use honey instead of sugar"
NEW = "user dilutes sugar with honey"
REWRITE = "user practices diluting sugar with honey every morning since college"

VEC = {OLD: [1.0, 0.0, 0.0], NEW: [0.98, 0.2, 0.0], REWRITE: [0.97, 0.24, 0.0]}


class _Vec(list):
    def tolist(self):
        return list(self)


class _Model:
    def encode(self, texts):
        return _Vec([VEC[t] for t in texts])


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "data" / "database" / "memory.db"
    init_database(p)
    conn = sqlite3.connect(str(p))
    yield conn
    conn.close()


@pytest.fixture
def col(tmp_path):
    return chromadb.PersistentClient(path=str(tmp_path / "vectors")).create_collection(
        "memory_facts", metadata={"hnsw:space": "cosine"})


def _record():
    return SimpleNamespace(c=Counter(), audn=Counter(), post_gate_drops=Counter())


def _rows(conn):
    return {r[0]: {"text": r[1], "superseded_by": r[2], "predicate": r[3],
                   "spans": json.loads(r[4]) if r[4] else None}
            for r in conn.execute("SELECT id, fact_text, superseded_by, predicate, "
                                  "evidence_spans FROM memory_facts")}


def _seed_turn_fact(conn, col, predicate):
    fid = ef.store_fact(conn, OLD, "decision", 0.9, "c0", "ADD", stamp=STAMP,
                        grounding="prose", predicate=predicate, object_text="honey",
                        source_turn_id="c0:0",
                        evidence_spans=[{"turn_id": "c0:0", "span": OLD}])
    ef.embed_fact(fid, OLD, "decision", col, _Model(), contract_version=V, grounding="prose")
    return fid


def _candidate(predicate):
    return {"fact": NEW, "category": "practice", "confidence": 0.9,
            "source_turn_id": "c1:0", "grounding": "prose", "predicate": predicate,
            "object_text": "sugar with honey",
            "evidence_spans": [{"turn_id": "c1:0", "span": NEW}]}


@pytest.fixture
def audn_update(monkeypatch):
    """The model rules UPDATE and returns a rewrite, as on the measured corpus."""
    def decide(text, similar):
        return ({"action": "UPDATE", "reasoning": "refines", "updated_fact": REWRITE}
                if similar else {"action": "ADD"})
    monkeypatch.setattr(ef, "make_audn_decision", decide)


def _store_turn(db, col, predicate, rec):
    ef.store_turn_facts(db, "c1", [_candidate(predicate)], col, _Model(), scope="personal",
                        stamp=STAMP, record=rec)
    return [i for i, r in _rows(db).items() if r["text"] != OLD]


# ---------------------------------------------------------------------------
# turn path: the stored text is the gated candidate, never the model's rewrite
# ---------------------------------------------------------------------------

def test_turn_update_stores_the_gated_candidate_text_not_the_rewrite(db, col, audn_update):
    old = _seed_turn_fact(db, col, "practices")
    rec = _record()
    new_ids = _store_turn(db, col, "practices", rec)
    assert len(new_ids) == 1, "exactly one new fact"
    new = _rows(db)[new_ids[0]]
    assert new["text"] == NEW, "UPDATE stored the AUDN model's unchecked rewrite"
    # The text and the spans that ground it describe the same sentence.
    assert [s["span"] for s in new["spans"]] == [NEW]
    # The vector is of the stored text too, or the next AUDN search compares against a
    # sentence the row does not hold.
    assert col.get(ids=[new_ids[0]])["documents"] == [NEW]
    # Same predicate: the supersession itself still happens.
    assert _rows(db)[old]["superseded_by"] == new_ids[0]


# ---------------------------------------------------------------------------
# predicate guard
# ---------------------------------------------------------------------------

def test_turn_update_across_a_predicate_change_is_stored_as_add(db, col, audn_update):
    old = _seed_turn_fact(db, col, "decided")
    rec = _record()
    new_ids = _store_turn(db, col, "practices", rec)
    rows = _rows(db)
    assert rows[old]["superseded_by"] is None, \
        "AUDN superseded a 'decided' fact with a 'practices' fact"
    assert len(new_ids) == 1 and rows[new_ids[0]]["superseded_by"] is None
    assert rows[new_ids[0]]["text"] == NEW
    assert rec.c["audn_update_cross_predicate_as_add"] == 1


def test_turn_update_from_an_absent_predicate_to_a_present_one_is_a_change(db, col,
                                                                          audn_update):
    old = _seed_turn_fact(db, col, None)
    rec = _record()
    _store_turn(db, col, "practices", rec)
    assert _rows(db)[old]["superseded_by"] is None
    assert rec.c["audn_update_cross_predicate_as_add"] == 1


def test_turn_update_predicate_comparison_ignores_case_and_whitespace(db, col, audn_update):
    old = _seed_turn_fact(db, col, "Practices ")
    rec = _record()
    new_ids = _store_turn(db, col, "practices", rec)
    assert _rows(db)[old]["superseded_by"] == new_ids[0]
    assert rec.c["audn_update_cross_predicate_as_add"] == 0


def test_cross_predicate_guard_reaches_the_serialised_run_record(db, col, audn_update):
    from baselayer.turn_contract import ExtractionRunRecord as RunRecord
    _seed_turn_fact(db, col, "decided")
    rec = RunRecord("turn", {})
    ef.store_turn_facts(db, "c1", [_candidate("practices")], col, _Model(), scope="personal",
                        stamp=STAMP, record=rec)
    counts = json.loads(json.dumps(rec.to_dict()))["counts"]
    assert counts["audn_update_cross_predicate_as_add"] == 1


# ---------------------------------------------------------------------------
# legacy sequential path (process_conversation)
# ---------------------------------------------------------------------------

def _legacy_run(monkeypatch, db, old_id, cand_predicate):
    monkeypatch.delenv("BASELAYER_TURN_CONTRACT", raising=False)
    cand = {"fact": NEW, "category": "practice", "confidence": 0.9, "predicate": cand_predicate,
            "object_text": "sugar with honey", "qualifier": None}
    monkeypatch.setattr(ef, "get_conversation_messages",
                        lambda *a, **k: [{"role": "user", "text": "x" * 50}])
    monkeypatch.setattr(ef, "extract_facts_from_conversation", lambda *a, **k: [dict(cand)])
    monkeypatch.setattr(ef, "find_similar_facts", lambda *a, **k: [
        {"fact_id": old_id, "fact_text": OLD, "similarity": 0.95}])
    monkeypatch.setattr(ef, "make_audn_decision", lambda text, similar: {
        "action": "UPDATE", "reasoning": "refines", "updated_fact": REWRITE})
    return ef.process_conversation({"id": "c1", "title": "t", "source": "chatgpt"}, db,
                                   None, None)


def _seed_legacy_fact(db, predicate):
    return ef.store_fact(db, OLD, "decision", 0.9, "c0", "ADD", predicate=predicate,
                         object_text="honey")


def test_legacy_update_across_a_predicate_change_is_stored_as_add(db, monkeypatch):
    old = _seed_legacy_fact(db, "decided")
    stored = _legacy_run(monkeypatch, db, old, "practices")
    rows = _rows(db)
    assert stored == 1
    assert rows[old]["superseded_by"] is None, "legacy AUDN superseded across predicates"
    new = [r for i, r in rows.items() if i != old]
    assert len(new) == 1 and new[0]["superseded_by"] is None
    # No supersession, so no merge either: the row carries the candidate's own sentence.
    assert new[0]["text"] == NEW


def test_legacy_same_predicate_update_still_supersedes(db, monkeypatch):
    old = _seed_legacy_fact(db, "practices")
    _legacy_run(monkeypatch, db, old, "practices")
    rows = _rows(db)
    new = [i for i in rows if i != old]
    assert rows[old]["superseded_by"] == new[0]


# ---------------------------------------------------------------------------
# legacy batch path (_process_legacy_result)
# ---------------------------------------------------------------------------

BATCH_FACT = {"subject": "user", "predicate": "values", "object": "speed over polish",
              "qualifier": "unknown", "category": "value", "temporal": "current",
              "confidence": 0.9}


def _batch_run(monkeypatch, db, old_id):
    from baselayer import batch_extract as be
    from tests.test_turn_batch_extract import _result
    monkeypatch.delenv("BASELAYER_TURN_CONTRACT", raising=False)
    db.row_factory = sqlite3.Row
    db.execute("INSERT INTO conversations (id, title, created_at, updated_at, message_count, "
               "source) VALUES ('conv-L', 't', 1.0, 2.0, 10, 'chatgpt')")
    be._ensure_extraction_chunks_done_table(db)
    monkeypatch.setattr(be, "find_similar_facts", lambda *a, **k: [
        {"fact_id": old_id, "fact_text": OLD, "similarity": 0.95}])
    monkeypatch.setattr(be, "make_audn_decision", lambda text, similar: {
        "action": "UPDATE", "reasoning": "refines", "updated_fact": REWRITE})
    counts = {"facts": 0, "errors": 0, "noops": 0, "processed": 0}
    meta = {"parent_conv_id": "conv-L", "chunk_idx": 0, "source": "chatgpt"}
    be._process_legacy_result(db, _result("c_0", [BATCH_FACT]), "c_0", meta, "batch-1",
                              collection=None, embed_model=None, corrections=[],
                              source_map={}, counts=counts)
    db.row_factory = None
    return counts


def test_batch_update_across_a_predicate_change_is_stored_as_add(db, monkeypatch):
    old = _seed_legacy_fact(db, "decided")
    _batch_run(monkeypatch, db, old)
    rows = _rows(db)
    assert rows[old]["superseded_by"] is None, "batch AUDN superseded across predicates"
    new = [r for i, r in rows.items() if i != old]
    assert len(new) == 1 and new[0]["superseded_by"] is None
    assert new[0]["text"] != REWRITE


def test_batch_same_predicate_update_still_supersedes(db, monkeypatch):
    old = _seed_legacy_fact(db, "values")
    _batch_run(monkeypatch, db, old)
    rows = _rows(db)
    new = [i for i in rows if i != old]
    assert len(new) == 1
    assert rows[old]["superseded_by"] == new[0]


# ---------------------------------------------------------------------------
# a target the user deleted: nothing is superseded, so nothing is merged
# ---------------------------------------------------------------------------
# `baselayer review` marks a fact 'user_review' and leaves its vector, and these two paths
# search without `conn`, so the model can still be shown a deleted fact. Storing its merge
# would write the deleted fact's content back as a live one.

def _delete_in_review(db, fact_id):
    db.execute("UPDATE memory_facts SET superseded_by = 'user_review' WHERE id = ?", (fact_id,))


def test_legacy_update_onto_a_user_deleted_fact_does_not_store_the_merge(db, monkeypatch):
    old = _seed_legacy_fact(db, "practices")
    _delete_in_review(db, old)
    _legacy_run(monkeypatch, db, old, "practices")
    rows = _rows(db)
    assert rows[old]["superseded_by"] == "user_review"
    assert [r["text"] for i, r in rows.items() if i != old] == [NEW]


def test_batch_update_onto_a_user_deleted_fact_does_not_store_the_merge(db, monkeypatch):
    old = _seed_legacy_fact(db, "values")
    _delete_in_review(db, old)
    _batch_run(monkeypatch, db, old)
    rows = _rows(db)
    assert rows[old]["superseded_by"] == "user_review"
    new = [r for i, r in rows.items() if i != old]
    assert len(new) == 1 and new[0]["text"] != REWRITE
