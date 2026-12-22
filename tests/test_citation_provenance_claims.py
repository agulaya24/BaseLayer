"""Which facts a claim rests on, on the static path (`baselayer run`).

The Citations API returns one text block per cited passage. Each was filed under the NUMBER of the
passage, so the second passage of claim A1 was recorded as claim A2's evidence, and `baselayer
provenance --claim A2` and MCP trace_claim showed it. A re-authored layer with no citations also
kept the links of the version it replaced. No API calls.
"""
from types import SimpleNamespace as NS

import pytest

import baselayer.author_layers as al
from tests.test_turn_extraction import env  # noqa: F401  (a temp corpus)

IDS = {0: "f0", 1: "f1", 2: "f2", 3: "f3"}


def _block(text, *facts):
    return NS(type="text", text=text, citations=[
        NS(type="content_block_location", document_index=0, start_block_index=i,
           end_block_index=i + 1) for i in facts] or None)


def _parse(blocks, layer="ANCHORS"):
    got = al._parse_citation_provenance(NS(content=blocks), [(0, IDS)], layer)
    return {e["claim_id"]: e["fact_ids"] for e in got}


@pytest.mark.parametrize("h1, h2", [("**A1. PLAIN WORDS**\n", "\n\n**A2. PROOF FIRST**\n"),
                                    ("### A1 | PLAIN WORDS\n", "\n\n### A2 | PROOF FIRST\n")])
def test_every_passage_goes_to_the_claim_it_is_in(h1, h2):
    assert _parse([_block(h1), _block("They say it plainly.", 0), _block(" "),
                   _block("They cut adjectives.", 1), _block(h2),
                   _block("They ask for the number.", 2)]) == {"A1": ["f0", "f1"], "A2": ["f2"]}


def test_a_passage_that_carries_its_own_header_and_core_context_modes():
    assert _parse([_block("**C1. SHORT**\nThey write short.", 0),
                   _block("\n\n**M1. AT WORK**\nThey lead with the ask.", 1)], "CORE") == {
        "C1": ["f0"], "M1": ["f1"]}


def test_a_passage_before_any_claim_is_no_claims_evidence():
    assert _parse([_block("This person, in short.", 3), _block("\n\n**A1. X**\n"),
                   _block("They say it plainly.", 0)]) == {"A1": ["f0"]}


def test_a_new_version_does_not_keep_the_old_versions_links(env, monkeypatch, tmp_path):
    monkeypatch.setattr(al, "get_db", env.get_db)
    monkeypatch.setattr(al, "IDENTITY_LAYERS_DIR", tmp_path / "layers")
    import baselayer.verify_provenance as vp
    monkeypatch.setattr(vp, "generate_vector_provenance", lambda layer: [])
    out = tmp_path / "layers" / "anchors.md"

    def links():
        c = env.get_db()
        try:
            return [tuple(r) for r in c.execute(
                "SELECT claim_id, fact_id, link_method FROM layer_claim_provenance")]
        finally:
            c.close()
    al.store_layer("ANCHORS", "**A1. OLD CLAIM**\nThey did X.\nprovenance: [F-f1]", out,
                   citation_provenance=[{"claim_id": "A1", "claim_text": "They did X.",
                                         "fact_ids": ["f0"]}])
    assert sorted(links()) == [("A1", "f0", "citation_api"), ("A1", "f1", "authoring")]
    al.store_layer("ANCHORS", "**A1. NEW CLAIM**\nThey do Y.", out, citation_provenance=[])
    assert links() == []
