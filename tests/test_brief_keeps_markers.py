"""The served brief is the composed one without its citations. It also lost [CONTESTED] and
[THIN ...], so a claim the evidence disagrees about was served as settled. No API calls.
"""
import baselayer.agent_pipeline as ap


def test_the_served_brief_keeps_what_qualifies_a_claim(tmp_path, monkeypatch):
    for name in ("UNIFIED_BRIEF_FILE", "UNIFIED_BRIEF_CITED_FILE", "IDENTITY_MODEL_FILE"):
        monkeypatch.setattr(ap, name, tmp_path / name)
    monkeypatch.setattr(ap, "IDENTITY_LAYERS_DIR", tmp_path)
    monkeypatch.setattr(ap, "_generate_identity_model", lambda text: None)
    ap.store_unified_brief(None, "They value speed over care [CONTESTED] [A1, P2]. They garden "
                                 "[C3] [THIN IN data].")
    served = (tmp_path / "UNIFIED_BRIEF_FILE").read_text(encoding="utf-8")
    assert "speed over care [CONTESTED]. They garden [THIN IN data]." in served
    assert "[A1" not in served and "[C3]" not in served
