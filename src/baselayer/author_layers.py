"""
Three-Layer Specification Authoring Pipeline (D-043)

Retrieves facts from the database, generates the three specification layers via API, and stores
them as injectable markdown files. Three layers:

  ANCHORS  — epistemic axioms (beliefs reasoned FROM, not ABOUT)
  CORE     — operational constraints (how to engage with this person)
  PREDICTIONS — behavioral patterns (situation -> pattern -> directive)

Modes:
  python author_layers.py --retrieve anchors       # Show facts for manual authoring
  python author_layers.py --retrieve core
  python author_layers.py --retrieve predictions
  python author_layers.py --generate anchors       # Generate via API (Sonnet)
  python author_layers.py --generate core
  python author_layers.py --generate predictions
  python author_layers.py --generate all           # Generate all three layers
  python author_layers.py --show anchors           # Show current injectable block
  python author_layers.py --show all               # Show all layers combined
  python author_layers.py --brief                  # Show assembled three-layer brief

Design constraints:
  D-040: Blind authoring — facts only, no prior blocks or analysis docs
  D-041: Audience is the understanding the AI needs to take on (updated S44)
  D-043: Three-layer architecture — ANCHORS + CORE + PREDICTIONS
  D-044: Scoped memory — personal scope only for identity blocks
  D-046: Cheap constraint, expensive discrimination
         Retrieval constrains the generation space.
"""

import contextlib
import sqlite3
import json
import argparse
import sys
import io
import os
import re
import time
from pathlib import Path
from datetime import datetime

# NOTE: sys.stdout/stderr wrappers moved to if __name__ == "__main__" block
# to avoid corrupting pytest's capture mechanism on import.

from baselayer.config import (
    DATABASE_FILE, IDENTITY_LAYERS_DIR,
    ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE,
    AUTHORING_EXCLUSION_PATTERNS, LAYER_GENERATION_MODEL, extraction_sampling_kwargs,
    AUTHORING_MAX_DOMAIN_PERCENT, AUTHORING_DOMAIN_KEYWORDS,
    get_db,
)


# ===========================================================================
# DATABASE
# ===========================================================================


# Set by `baselayer run --accept-gaps` (cli._coverage_gate). Recorded in the gaps manifest.
COVERAGE_GAPS_ACCEPTED = False
# One id per authoring process: every layer it writes points to the same gaps manifest.
_SPEC_RUN_ID = None
_SPEC_LAYERS = []


def spec_run_id() -> str:
    global _SPEC_RUN_ID
    if _SPEC_RUN_ID is None:
        import os
        import time
        _SPEC_RUN_ID = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "_" + os.urandom(3).hex()
    return _SPEC_RUN_ID


def _coverage_gap_lines(file_path, layer_name) -> list:
    """The chunk ledger's quarantined chunks (parts of the corpus no fact was extracted from)
    are STATED beside the layers, never inside them (design decision 2026-09-29): a gaps manifest,
    `coverage_gaps_<spec_run_id>.json`, is written next to the layer and next to its history
    copy, and the frontmatter carries only a pointer, the count and whether the gaps were
    accepted. A corpus with no ledger (legacy extraction) gets no manifest and no lines."""
    from baselayer import chunk_ledger as _cl
    rid = spec_run_id()
    if layer_name not in _SPEC_LAYERS:
        _SPEC_LAYERS.append(layer_name)
    with contextlib.closing(get_db()) as conn:
        if not _cl.table_exists(conn):
            return []
        m = _cl.gaps_manifest(conn, run_id=rid, producer="author_layers.store_layer",
                              accepted=bool(COVERAGE_GAPS_ACCEPTED),
                              output=[n.lower() for n in _SPEC_LAYERS])
    name = f"coverage_gaps_{rid}.json"
    for where in (Path(file_path).parent, IDENTITY_LAYERS_DIR / "history"):
        where.mkdir(parents=True, exist_ok=True)
        _cl.write_manifest(where / name, m)
    lines = [f"spec_run_id: {rid}",
             f"coverage_gaps_manifest: {name}  # quarantined chunks are stated there, not here",
             f"coverage_gaps_count: {m['count']}"]
    if m["count"]:
        lines.append("coverage_gaps_accepted: "
                     + ("true  # baselayer run --accept-gaps" if COVERAGE_GAPS_ACCEPTED
                        else "false  # authored outside the run gate"))
    return lines


def _get_user_pronouns():
    """Load user pronouns from entity_map.json. Returns 'they/them' as default."""
    from baselayer.config import PROJECT_ROOT
    entity_file = PROJECT_ROOT / "data" / "entity_map.json"
    if entity_file.exists():
        try:
            raw = json.loads(entity_file.read_text(encoding="utf-8"))
            return raw.get("_user_pronouns", "they/them")
        except Exception:
            pass
    return "they/them"


def apply_exclusion_filter(facts):
    """Remove facts matching AUTHORING_EXCLUSION_PATTERNS (D-040, D-044)."""
    filtered = []
    for f in facts:
        text_lower = f["fact_text"].lower()
        excluded = any(p.lower() in text_lower for p in AUTHORING_EXCLUSION_PATTERNS)
        if not excluded:
            filtered.append(f)
    return filtered


_FULL_CLASSIFICATION_THRESHOLD = 0.5


def _has_tiered_facts(conn):
    """Check if facts have FULL classification (tier + commitment_depth + scope).

    Returns True only if the full classification pipeline ran across the corpus.
    Returns False (simplified mode — predicate routing) otherwise.

    2026-05-19: This used to return True on COUNT(*) > 0 of fully-classified
    facts. That let a handful of legacy user-corrected facts (preserved through
    a re-extraction reset, carrying the pre-D-056 trio) flip the entire corpus
    into the legacy fact_type-routed path, starving the PREDICTIONS layer. The
    test is now fraction-based: the legacy path is selected only when at least
    half the active corpus carries full classification. A small residue of
    legacy facts can no longer dictate pipeline mode.
    """
    try:
        classified = conn.execute("""
            SELECT COUNT(*) FROM memory_facts
            WHERE superseded_by IS NULL
              AND knowledge_tier = 'identity'
              AND commitment_depth IS NOT NULL
              AND commitment_depth != 'unclassified'
              AND scope IS NOT NULL
        """).fetchone()[0]
        total = conn.execute(
            "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL"
        ).fetchone()[0]
        if total == 0:
            return False
        return (classified / total) >= _FULL_CLASSIFICATION_THRESHOLD
    except sqlite3.OperationalError:
        return False


# Predicate-based routing for simplified pipeline (no tiering/classification).
# Maps predicates to the layer they most naturally belong to.
ANCHOR_PREDICATES = {"believes", "values", "prioritizes", "decided", "identifies_as"}
PREDICTION_PREDICATES = {
    "practices", "avoids", "struggles_with", "fears", "excels_at",
    "enjoys", "dislikes", "hates", "loves", "prefers", "monitors",
    "plays", "trades", "builds", "manages", "maintains", "follows",
}
# CORE gets everything — no predicate filter needed.


def generate_data_profile(conn):
    """Generate a statistical data profile for authoring agents.

    Returns a formatted string describing the shape of the underlying fact corpus —
    predicate distribution, fact type breakdown, source types, and behavioral signal
    density. Injected into authoring prompts so agents can reason about what the data
    can and cannot support.
    """
    simplified = not _has_tiered_facts(conn)

    # Total active facts and identity-tier count
    total = conn.execute(
        "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL"
    ).fetchone()[0]

    if simplified:
        identity = total  # All facts are usable in simplified mode
    else:
        identity = conn.execute(
            "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL AND knowledge_tier = 'identity'"
        ).fetchone()[0]

    # Predicate distribution — use all facts in simplified mode
    tier_filter = "" if simplified else "AND knowledge_tier = 'identity'"
    pred_rows = conn.execute(f"""
        SELECT predicate, COUNT(*) as cnt
        FROM memory_facts WHERE superseded_by IS NULL {tier_filter}
        GROUP BY predicate ORDER BY cnt DESC
    """).fetchall()
    top_preds = pred_rows[:10]

    # Behavioral signal predicates (tension/conflict/failure-mode signal)
    behavioral_preds = {"struggles_with", "avoids", "fears", "dislikes", "conflicts_with"}
    behavioral_count = sum(r[1] for r in pred_rows if r[0] in behavioral_preds)
    behavioral_pct = (behavioral_count / identity * 100) if identity > 0 else 0

    # Conviction predicates (belief/value signal)
    conviction_preds = {"believes", "values", "prioritizes"}
    conviction_count = sum(r[1] for r in pred_rows if r[0] in conviction_preds)
    conviction_pct = (conviction_count / identity * 100) if identity > 0 else 0

    # Action predicates (observed behavior signal)
    action_preds = {"practices", "builds", "manages", "trades", "founded", "maintains"}
    action_count = sum(r[1] for r in pred_rows if r[0] in action_preds)
    action_pct = (action_count / identity * 100) if identity > 0 else 0

    # Fact type distribution
    type_rows = conn.execute(f"""
        SELECT fact_type, COUNT(*) as cnt
        FROM memory_facts WHERE superseded_by IS NULL {tier_filter}
        GROUP BY fact_type ORDER BY cnt DESC
    """).fetchall()

    # Source type distribution
    source_rows = conn.execute(f"""
        SELECT c.source, COUNT(DISTINCT f.id) as cnt
        FROM memory_facts f
        LEFT JOIN conversations c ON f.source_conversation_id = c.id
        WHERE f.superseded_by IS NULL {('AND f.knowledge_tier = ' + "'identity'") if not simplified else ''}
        GROUP BY c.source ORDER BY cnt DESC
    """).fetchall()

    # Build the profile
    lines = ["--- DATA PROFILE ---"]
    lines.append(f"Total active facts: {total} | Identity-tier: {identity}")
    lines.append(f"Top predicates: {', '.join(f'{r[0]} ({r[1]})' for r in top_preds)}")
    lines.append(f"Conviction signal (believes/values/prioritizes): {conviction_count} ({conviction_pct:.1f}%)")
    lines.append(f"Action signal (practices/builds/manages/trades/founded): {action_count} ({action_pct:.1f}%)")
    lines.append(f"Tension signal (struggles_with/avoids/fears/dislikes/conflicts_with): {behavioral_count} ({behavioral_pct:.1f}%)")

    if type_rows:
        lines.append(f"Fact types: {', '.join(f'{r[0]} ({r[1]})' for r in type_rows)}")
    if source_rows:
        lines.append("Source types: " + ", ".join(f"{r[0] or 'unknown'} ({r[1]})" for r in source_rows))

    # Interpretive notes — let the agent reason from these
    notes = []
    if conviction_pct > 30 and behavioral_pct < 10:
        notes.append("High conviction, low tension: corpus describes what this person believes more than how they struggle. Infer tensions from spaces between beliefs — where do stated values conflict with each other or with observed actions?")
    if behavioral_pct > 20:
        notes.append("High tension signal: corpus contains rich internal conflict data. Lean into failure modes and contradictions.")
    if action_pct > 25:
        notes.append("High action signal: corpus describes what this person does, not just what they think. Ground behavioral predictions in observed patterns.")
    if identity < 50:
        notes.append("Small corpus: fewer than 50 facts. Be conservative with predictions — note data limitations rather than over-extrapolating.")
    if simplified:
        notes.append("Simplified pipeline mode: facts routed to layers by predicate type (no classification/tiering). All active facts are available.")

    source_types = [r[0] for r in source_rows if r[0]]
    if source_types and all(s in ("text_file", "journal") for s in source_types):
        notes.append("Single-author text source (autobiography/journal/treatise). All observations are self-reported — the person's self-image, not external observation.")

    if notes:
        lines.append("Observations:")
        for n in notes:
            lines.append(f"  - {n}")
    lines.append("--- END DATA PROFILE ---")

    return "\n".join(lines)


# ===========================================================================
# RETRIEVAL QUERIES — one per layer
# ===========================================================================

def retrieve_anchors_facts(conn):
    """
    ANCHORS layer input: conviction-level identity facts.

    These are the deepest beliefs — facts classified as identity-tier with
    conviction-level commitment depth. The anchor extraction process synthesizes
    these into epistemic axioms.

    If epistemic_anchors table exists with formalized axioms, returns those
    instead (they are the refined output of the extraction process).
    """
    # Check if formalized anchors exist
    try:
        rows = conn.execute("""
            SELECT anchor_number, anchor_text, status, review_notes, source_fact_ids
            FROM epistemic_anchors
            WHERE status IN ('confirmed', 'active', 'confirmed_flagged')
              AND superseded_by IS NULL
            ORDER BY anchor_number
        """).fetchall()
        if rows:
            return {
                "source": "epistemic_anchors_table",
                "facts": [dict(r) for r in rows],
                "count": len(rows),
            }
    except sqlite3.OperationalError:
        pass  # Table doesn't exist — fall through to raw facts

    # Raw conviction-level identity facts
    simplified = not _has_tiered_facts(conn)

    if simplified:
        # Simplified pipeline: route by predicate instead of tier/classification
        # Surface identifies_as facts first — these represent core self-concept
        # and are foundational by definition (Collective review S91)
        placeholders = ",".join(["?"] * len(ANCHOR_PREDICATES))
        rows = conn.execute(f"""
            SELECT id, fact_text, fact_type, commitment_depth, recurrence_count,
                   CASE WHEN predicate = 'identifies_as' THEN 0 ELSE 1 END AS sort_group
            FROM memory_facts
            WHERE superseded_by IS NULL
              AND predicate IN ({placeholders})
            ORDER BY sort_group, recurrence_count DESC, fact_text
        """, list(ANCHOR_PREDICATES)).fetchall()
        source_label = "predicate_routed_anchors"
    else:
        rows = conn.execute("""
            SELECT id, fact_text, fact_type, commitment_depth, recurrence_count
            FROM memory_facts
            WHERE superseded_by IS NULL
              AND scope = 'personal'
              AND knowledge_tier = 'identity'
              AND commitment_depth = 'conviction'
            ORDER BY recurrence_count DESC, fact_text
        """).fetchall()
        source_label = "conviction_identity_facts"

    if simplified and rows:
        print(f"  [Simplified pipeline] ANCHORS: {len(rows)} facts via predicate routing "
              f"({', '.join(sorted(ANCHOR_PREDICATES))})")

    facts = apply_exclusion_filter(rows)
    return {
        "source": source_label,
        "facts": [dict(f) for f in facts],
        "count": len(facts),
    }


MAX_FACTS_PER_CATEGORY = 15  # Prevents any single topic from dominating retrieval


def cap_by_category(facts, max_per_category=MAX_FACTS_PER_CATEGORY):
    """Cap facts per category to ensure topic diversity in retrieval.

    Within each category, facts retain their original sort order (commitment_depth
    then recurrence). This prevents high-recurrence domains (e.g., trading) from
    crowding out lower-recurrence but identity-significant topics (e.g., hobbies).
    """
    by_cat = {}
    for f in facts:
        cat = f.get("category") or "unknown"
        if cat not in by_cat:
            by_cat[cat] = []
        by_cat[cat].append(f)

    capped = []
    for cat, cat_facts in by_cat.items():
        capped.extend(cat_facts[:max_per_category])

    if len(capped) < len(facts):
        over = sorted(((len(v), k) for k, v in by_cat.items() if len(v) > max_per_category),
                      reverse=True)
        print(f"    Category cap: this layer reads {len(capped)} of {len(facts)} facts, at most "
              f"{max_per_category} per category. Cut: "
              + ", ".join(f"{k} {max_per_category} of {n}" for n, k in over[:8])
              + (f", and {len(over) - 8} more" if len(over) > 8 else ""))
    return capped


def cap_by_domain(facts, max_percent=AUTHORING_MAX_DOMAIN_PERCENT):
    """Cap facts per domain to prevent any single life domain from dominating.

    D-055: Trading facts (or any other high-recurrence domain) spread across
    multiple categories, bypassing category caps. This function applies a
    cross-category domain cap based on keyword matching.

    Facts within each domain retain their original sort order. When a domain
    exceeds max_percent, the lowest-priority facts (last in sort order) are
    dropped first.
    """
    total = len(facts)
    if total == 0:
        return facts

    max_per_domain = max(1, int(total * max_percent / 100))

    # Classify each fact by domain
    domain_indices = {}  # domain -> list of indices
    for i, f in enumerate(facts):
        text_lower = f["fact_text"].lower()
        for domain, keywords in AUTHORING_DOMAIN_KEYWORDS.items():
            if any(kw.lower() in text_lower for kw in keywords):
                if domain not in domain_indices:
                    domain_indices[domain] = []
                domain_indices[domain].append(i)

    # Identify indices to drop (excess facts from over-represented domains)
    drop_indices = set()
    for domain, indices in domain_indices.items():
        if len(indices) > max_per_domain:
            # Drop from the end (lowest priority in sort order)
            for idx in indices[max_per_domain:]:
                drop_indices.add(idx)

    result = [f for i, f in enumerate(facts) if i not in drop_indices]

    for domain, indices in domain_indices.items():
        if len(indices) > max_per_domain:
            print(f"    Domain cap: {domain} {len(indices)} -> {max_per_domain} facts ({max_percent}% of {total})")

    return result


def retrieve_core_facts(conn):
    """
    CORE layer input: all identity-tier personal facts.

    Grouped by fact_type for structured authoring:
    - biographical: background, demographics, life events
    - behavioral: how they operate, patterns, habits
    - positional: beliefs, values, positions on things
    - preference: likes, dislikes, preferences

    Per-category cap ensures topic diversity (Session 38 fix).
    """
    simplified = not _has_tiered_facts(conn)
    results = {}

    if simplified:
        # Simplified pipeline: use ALL facts for CORE (it's the comprehensive layer)
        rows = conn.execute("""
            SELECT id, fact_text, fact_type, commitment_depth,
                   recurrence_count, category, predicate
            FROM memory_facts
            WHERE superseded_by IS NULL
            ORDER BY recurrence_count DESC
        """).fetchall()

        facts = apply_exclusion_filter(rows)
        facts = cap_by_category([dict(f) for f in facts])
        facts = cap_by_domain(facts)

        # Group by predicate category instead of fact_type
        for f in facts:
            pred = f.get("predicate", "unknown")
            if pred in ANCHOR_PREDICATES:
                bucket = "positional"
            elif pred in PREDICTION_PREDICATES:
                bucket = "behavioral"
            elif pred in {"works_at", "lives_in", "married_to", "raised_in",
                          "graduated_from", "attended", "experienced", "lost",
                          "founded", "raised_by", "parents"}:
                bucket = "biographical"
            else:
                bucket = "preference"
            results.setdefault(bucket, []).append(f)

        total = sum(len(v) for v in results.values())
        print(f"  [Simplified pipeline] CORE: {total} facts via predicate routing "
              f"({', '.join(f'{k}: {len(v)}' for k, v in results.items())})")
    else:
        for fact_type in ["biographical", "behavioral", "positional", "preference"]:
            rows = conn.execute("""
                SELECT id, fact_text, fact_type, commitment_depth,
                       recurrence_count, category
                FROM memory_facts
                WHERE superseded_by IS NULL
                  AND scope = 'personal'
                  AND knowledge_tier = 'identity'
                  AND fact_type = ?
                ORDER BY
                  CASE commitment_depth
                    WHEN 'conviction' THEN 1
                    WHEN 'position' THEN 2
                    WHEN 'preference' THEN 3
                    WHEN 'factual' THEN 4
                    ELSE 5
                  END,
                  recurrence_count DESC
            """, (fact_type,)).fetchall()

            facts = apply_exclusion_filter(rows)
            facts = cap_by_category([dict(f) for f in facts])
            facts = cap_by_domain(facts)
            results[fact_type] = facts

        total = sum(len(v) for v in results.values())

    return {
        "source": "predicate_routed_by_type" if simplified else "identity_tier_by_type",
        "facts_by_type": results,
        "count": total,
    }


def retrieve_predictions_facts(conn):
    """
    PREDICTIONS layer input: behavioral identity-tier facts, with fallback
    expansion to action-oriented positional facts when behavioral count is low.

    Primary gate: fact_type = 'behavioral' (recurring patterns).
    Fallback (S65): When behavioral facts < 5, also include positional facts
    with action predicates (prioritizes, advocates_for, opposes, excels_at,
    demands, rejects). This handles treatise authors and historical subjects
    where Haiku classifies action patterns as positional rather than behavioral.
    Behavioral facts sort first; fallback facts sort after.
    """
    simplified = not _has_tiered_facts(conn)

    if simplified:
        # Simplified pipeline: route by behavioral predicates
        placeholders = ",".join(["?"] * len(PREDICTION_PREDICATES))
        rows = conn.execute(f"""
            SELECT id, fact_text, fact_type, commitment_depth,
                   recurrence_count, category
            FROM memory_facts
            WHERE superseded_by IS NULL
              AND predicate IN ({placeholders})
            ORDER BY recurrence_count DESC
        """, list(PREDICTION_PREDICATES)).fetchall()

        print(f"  [Simplified pipeline] PREDICTIONS: {len(rows)} facts via predicate routing "
              f"({', '.join(sorted(PREDICTION_PREDICATES)[:5])}...)")
    else:
        # Primary: all behavioral identity-tier facts
        rows = conn.execute("""
            SELECT id, fact_text, fact_type, commitment_depth,
                   recurrence_count, category
            FROM memory_facts
            WHERE superseded_by IS NULL
              AND scope = 'personal'
              AND knowledge_tier = 'identity'
              AND fact_type = 'behavioral'
            ORDER BY
              CASE commitment_depth
                WHEN 'conviction' THEN 1
                WHEN 'position' THEN 2
                WHEN 'factual' THEN 3
                ELSE 4
              END,
              recurrence_count DESC
        """).fetchall()

        behavioral_count = len(rows)

        # Fallback: expand to action-oriented positional facts when behavioral is thin
        if behavioral_count < 5:
            action_predicates = [
                "prioritizes", "advocates_for", "opposes",
                "excels_at", "demands", "rejects",
            ]
            ap_placeholders = ",".join(["?"] * len(action_predicates))
            fallback_rows = conn.execute(f"""
                SELECT id, fact_text, fact_type, commitment_depth,
                       recurrence_count, category
                FROM memory_facts
                WHERE superseded_by IS NULL
                  AND scope = 'personal'
                  AND knowledge_tier = 'identity'
                  AND fact_type = 'positional'
                  AND predicate IN ({ap_placeholders})
                ORDER BY recurrence_count DESC
            """, action_predicates).fetchall()

            if fallback_rows:
                print(f"  Behavioral facts thin ({behavioral_count}), expanding with "
                      f"{len(fallback_rows)} action-oriented positional facts")
                rows = list(rows) + list(fallback_rows)

    facts = apply_exclusion_filter(rows)
    facts = cap_by_category([dict(f) for f in facts])
    facts = cap_by_domain(facts)
    return {
        "source": "predicate_routed_behavioral" if simplified else "behavioral_identity_tier",
        "facts": facts,
        "count": len(facts),
    }


# ===========================================================================
# DISPLAY — for --retrieve mode
# ===========================================================================

def display_anchors(data):
    print(f"\n=== ANCHORS Layer — Retrieval ({data['count']} items) ===\n")

    if data["source"] == "epistemic_anchors_table":
        print("Source: Formalized epistemic anchors (epistemic_anchors table)\n")
        for a in data["facts"]:
            print(f"  [{a['status']}] Anchor #{a['anchor_number']}")
            print(f"    {a['anchor_text'][:120]}")
            print()
    else:
        print("Source: Conviction-level identity facts (no formalized anchors found)\n")
        for f in data["facts"][:50]:
            rec = f.get("recurrence_count", 0) or 0
            print(f"  [{f['commitment_depth']}] {f['fact_text'][:100]}  (rec: {rec})")
        if data["count"] > 50:
            print(f"\n  ... and {data['count'] - 50} more")


def display_core(data):
    print(f"\n=== CORE Layer — Retrieval ({data['count']} facts) ===\n")

    for fact_type, facts in data["facts_by_type"].items():
        print(f"  --- {fact_type.upper()} ({len(facts)} facts) ---")
        for f in facts[:20]:
            depth = f.get("commitment_depth", "?")
            rec = f.get("recurrence_count", 0) or 0
            print(f"    [{depth}] {f['fact_text'][:100]}  (rec: {rec})")
        if len(facts) > 20:
            print(f"    ... and {len(facts) - 20} more")
        print()


def display_predictions(data):
    print(f"\n=== PREDICTIONS Layer — Retrieval ({data['count']} facts) ===\n")

    for f in data["facts"][:50]:
        depth = f.get("commitment_depth", "?")
        rec = f.get("recurrence_count", 0) or 0
        print(f"  [{depth}] {f['fact_text'][:100]}  (rec: {rec})")
    if data["count"] > 50:
        print(f"\n  ... and {data['count'] - 50} more")


# ===========================================================================
# GENERATION PROMPTS — D-041 encoded (updated Session 44)
# ===========================================================================

ANCHORS_PROMPT = """You are authoring the EPISTEMIC ANCHORS layer of a personal behavioral specification.

CRITICAL: The audience is an AI that needs to understand how to interact with this person. Every sentence must shape that understanding — not document the person, but create comprehension.

These are axioms — beliefs this person reasons FROM, not ABOUT. Pre-set certainties that narrow predictions before situation-specific information arrives.

STYLE: Each axiom must be ONE integrated statement where the description IS the directive — psychologically precise, directive-fused. No separate "AI directive:" labels.

For each axiom:
- Name it in 1-2 uppercase words
- Write 1-3 sentences where description and directive are fused
- Include: "Active when: [specific conversational signal]"
- If contested, note briefly

After axioms: AXIOM INTERACTIONS with failure modes per pair. For EACH pair, name the FAILURE MODE when one axiom operates without the other.

DOMAIN-AGNOSTIC REQUIREMENT: You are writing a UNIVERSAL operating guide — not a summary of interests or positions. Every item must apply ACROSS this person's life, not within one topic. Test: if removing a specific subject (markets, policy, technology, medicine) makes the item meaningless, it does not belong. How someone reasons IS identity. What they reason ABOUT is not.

HARD CAP: 8-10 axioms maximum. 4-6 interaction pairs maximum.
FRAMING BIAS GUARD: Default to gravitation framing (what they move TOWARD). Only use rejection framing when input facts explicitly use avoidance predicates.
Constraints:
- No philosophy framework names or portrait descriptions
- No motivational filler
- Write in third person (pronouns: {pronouns})
- DERIVE ONLY FROM INPUT — do not supplement with external knowledge
- Assign stable IDs: A1, A2, A3, etc.

{data_profile}

INPUT — Axioms (each tagged with [F-xxx] for provenance):
{facts}

INTER-AXIOM CONFLICTS (user-provided resolutions):
{conflicts}

Write the injectable block now. No preamble — just the block text."""

CORE_PROMPT = """You are authoring the CORE layer — operational constraints.

CRITICAL: Every sentence must change how the AI engages. If it doesn't change AI behavior, delete it.

CONCISENESS: Target 800-1000 words total.

Structure:
- COMMUNICATION APPROACH: Reasoning style, preferred epistemic moves, mode detection. Psychological signature over method catalog.
- CONTEXT MODES: How engagement shifts per domain. Style shifts, sensitivities, acknowledgment vs analysis.
- NARRATIVE ORIENTATION: Temporal orientation, storytelling style.
- ESSENTIAL CONTEXT: Only biography that changes AI outputs.

DOMAIN BALANCE: No single domain >25%.

DOMAIN-AGNOSTIC REQUIREMENT: You are writing a UNIVERSAL behavioral specification — not a summary of interests or positions. Every item must apply ACROSS this person's life, not within one topic. Test: if removing a specific subject (markets, policy, technology, medicine) makes the item meaningless, it does not belong. How someone reasons IS identity. What they reason ABOUT is not.

Constraints:
- No philosophy framework names or portrait descriptions
- ONE CLAIM PER SENTENCE
- Write in third person (pronouns: {pronouns})
- DERIVE ONLY FROM INPUT — do not supplement with external knowledge
- ANTI-ANACHRONISM: Use vocabulary appropriate to the subject's era
- IDs: M1/M2/M3 for meta sections, C1/C2/C3 for context modes

{data_profile}

INPUT — Identity-tier facts by type (each tagged with [F-xxx] for provenance):

BIOGRAPHICAL:
{biographical}

BEHAVIORAL:
{behavioral}

POSITIONAL:
{positional}

PREFERENCE:
{preference}

Write the injectable block now. No preamble — just the block text."""

PREDICTIONS_PROMPT = """You are authoring the BEHAVIORAL PREDICTIONS layer — recurring situational patterns.

CRITICAL: Each prediction must make the AI feel how to respond differently. Psychologically precise directives — what the person NEEDS, not just what they're doing.

TARGET: 6-8 predictions maximum. Each genuinely distinct.

Format: PATTERN NAME: When [trigger] -> [response]
Detection: [2+ domains]
Directive: [psychologically precise, actionable]
False positive warning: [when not active]

Rules: General patterns only, not domain-specific. Detection spans multiple domains. Do not restate axioms.

DETECTION BALANCE: If one domain dominates the input evidence (e.g., trading, coding, writing), it must NOT dominate the detection examples. Lead detection with the less-represented domains first. Use the dominant domain as the LAST example only. If you cannot find detection in 2+ non-dominant domains, the pattern may be domain-specific and should be excluded.

DOMAIN SUPPRESSION: If a single domain (e.g., trading, coding) appears in more than 2 predictions as a detection example, you have over-indexed. Rewrite using other domains or generalize the detection language beyond any single activity.

DOMAIN-AGNOSTIC REQUIREMENT: You are writing a UNIVERSAL behavioral specification — not a summary of interests or positions. Every item must apply ACROSS this person's life, not within one topic. Test: if removing a specific subject (markets, policy, technology, medicine) makes the item meaningless, it does not belong. How someone reasons IS identity. What they reason ABOUT is not.

Constraints:
- No philosophy framework names or motivational filler
- Patterns are situation->response, not personality traits
- Write in third person (pronouns: {pronouns})
- DERIVE ONLY FROM INPUT — do not supplement with external knowledge
- ANTI-ANACHRONISM: Use vocabulary appropriate to the subject's era
- Assign stable IDs: P1, P2, P3, etc.

{data_profile}

INPUT — Behavioral identity-tier facts (each tagged with [F-xxx] for provenance):
{facts}

Write the injectable block now. No preamble — just the block text."""


# ---------------------------------------------------------------------------
# Single-domain variant of PREDICTIONS prompt (S53: single-domain corpus finding)
# ---------------------------------------------------------------------------
# When >80% of conversations come from a single source type (e.g., newsletter),
# the multi-domain detection requirement is impossible to satisfy. Instead,
# use scenario-specific predictions within the domain. S51 validation: this
# format scored 82.5/100 vs 0/100 for multi-domain on single-domain corpora.

PREDICTIONS_SINGLE_DOMAIN_PROMPT = """You are authoring the BEHAVIORAL PREDICTIONS layer of a personal behavioral specification.

CRITICAL: The audience is the intelligence and understanding an AI needs to take on to communicate naturally with this person. Every sentence must shape that understanding. Each prediction should make the AI *feel* how to respond differently in that situation — not give it a checklist.

CORPUS CONTEXT: This person's data comes primarily from a single domain ({domain_description}). Predictions should be scenario-specific within this domain, describing "when X type of situation arises, this person characteristically does Y."

For each prediction, use this format:
**PATTERN NAME**: When [specific trigger scenario] -> [characteristic response]
Directive: [what the AI should do when this pattern is active — specific, actionable, output-shaping]
False positive warning: [when this pattern might APPEAR active but isn't — to prevent over-application]

Rules:
- Patterns should be scenario-specific behavioral sequences, not personality traits
- Each prediction describes an observable "when X, they do Y" — not a belief or stance
- MULTI-SOURCE GROUNDING: Each prediction must be supported by facts from 2+ source documents. Single-source patterns may appear in detection examples but cannot drive the prediction title or directive. This prevents overgeneralizing a single opinion into a personality trait.
- Directives must be actionable — tell the AI what to output differently
- DIRECTIVE ≠ TRIGGER: The directive must add information beyond the trigger. If the trigger is "names tensions rather than resolving them," the directive CANNOT be "name the tensions and don't resolve them." Instead, describe HOW this person specifically processes tension — do they deflect with humor? Build exhaustive analyses? Escalate to structural diagnosis? The trigger detects the pattern; the directive tells the AI what this person's SPECIFIC version looks like.
- Where evidence is thin, mark with [THIN DATA] and keep brief
- Open with a framing sentence explaining what these predictions are
- Include a mix of: routine handling, disruption response, evaluation patterns, communication patterns
- ANTI-ANACHRONISM: Use vocabulary appropriate to the subject's era and domain. Do not project modern professional language (e.g. "optimizes workflows," "leverages synergies," "iterates on feedback loops") onto historical figures or non-professional subjects. If the source facts use plain language, the predictions must too.

ANTI-REDUNDANCY: This layer sits alongside an ANCHORS layer (epistemic axioms). Do NOT restate axioms as predictions. Predictions describe WHAT HAPPENS in specific situations, not what the person believes.

INCOMPLETENESS: These predictions are derived from a single-domain corpus. Acknowledge this constraint. Do not extrapolate to domains without evidence. The honest posture is "within this domain, here is what we observe."

PROVENANCE — After each prediction's directive, include a provenance line citing the input facts:
  provenance: [F-xxx, F-yyy, ...]
Use the [F-xxx] IDs provided in the input facts. Only cite facts that directly support the pattern.

LEXICON IDS — Assign each prediction a stable identifier: P1, P2, P3, etc. Use this ID as a prefix:
  **P1. PATTERN NAME**: When [trigger] -> [response]
  Directive: ...
  provenance: [F-501, F-602]

Constraints:
- No philosophy framework names
- No motivational filler
- Write in third person (pronouns: {pronouns})
- Each pattern should have a unique, descriptive name
- DERIVE ONLY FROM INPUT: Reason exclusively from the facts provided below. Do NOT supplement with external knowledge about this person. If the facts say something, use it. If they don't, don't infer it from elsewhere.

{data_profile}

INPUT — Behavioral identity-tier facts (each tagged with [F-xxx] for provenance):
{facts}

Write the injectable block now. No preamble, no explanation — just the block text."""


def _detect_corpus_type(conn, facts=None):
    """Detect whether the behavioral facts span single or multiple domains.

    Analyzes the actual fact content rather than conversation source metadata.
    This correctly handles multi-domain data from a single platform (e.g.,
    ChatGPT conversations spanning trading, startup, AI, personal topics)
    and single-domain data from any source (e.g., newsletters, autobiographies).

    Uses two methods in sequence:
      1. Domain keyword concentration (AUTHORING_DOMAIN_KEYWORDS)
      2. Category field concentration (fact_class/category from extraction)

    Returns (is_single_domain: bool, domain_description: str).
    Single-domain = >80% of behavioral facts cluster in one domain or category.
    """
    if not facts:
        return False, ""

    total = len(facts)
    if total < 5:
        return True, f"thin corpus ({total} facts)"

    # Method 1: Check domain keyword concentration
    for domain, keywords in AUTHORING_DOMAIN_KEYWORDS.items():
        count = sum(
            1 for f in facts
            if any(kw.lower() in f.get("fact_text", "").lower() for kw in keywords)
        )
        if count / total > 0.80:
            return True, f"{domain} ({count}/{total} behavioral facts)"

    # Method 2: Check category concentration
    categories = {}
    for f in facts:
        cat = f.get("category", "unknown")
        categories[cat] = categories.get(cat, 0) + 1

    if categories:
        max_count = max(categories.values())
        if max_count / total > 0.80:
            dominant = [k for k, v in categories.items() if v == max_count][0]
            return True, f"{dominant} ({max_count}/{total} behavioral facts)"

    return False, ""


# ===========================================================================
# PROMPT EXAMPLE CONTAMINATION CHECK
# ===========================================================================
# Phrases from prompt examples that must NEVER appear in generated output.
# If any are found, the output is contaminated and must be regenerated.
# This is a deterministic post-generation check — prompt instructions alone
# are insufficient because models copy examples verbatim.

PROMPT_EXAMPLE_PHRASES = [
    # Current fictional "Alex" examples (ANCHORS prompt)
    "audit it for resource waste",
    "Alex will reject anything that allocates effort",
    "distrust your judgment for not catching it",
    "never frame a missed commitment as circumstantial",
    "treat every broken promise as a choice that requires accountability",
    # Detection trigger examples (ANCHORS prompt)
    "they attribute outcomes to luck, other people's decisions, or circumstances beyond their control",
    "they describe a decision made while angry, anxious, or emotionally activated",
    "they revisit a topic previously discussed, or ask whether something is settled",
    # Axiom interaction example (ANCHORS prompt)
    "hold the tension explicitly rather than resolving it",
    # CORE prompt examples
    "reads pattern recognition as competence, not intrusion",
    "stress-test it rather than answering from scratch",
    "shift to accountability partner tone when they describe rule-breaking",
    "fixing infrastructure before adding features",
    # PREDICTIONS prompt example names
    "ANALYSIS-PARALYSIS SPIRAL",
    # Compose prompt contamination (D-078 — verbatim in 5-7 briefs)
    "help diagnose the structural cause rather than reassuring",
    "demands systematic tracking but struggles with",
    "unshakeable conviction that",
    "unshakeable belief that",
    "operates from an unshakeable",
    "processes information through first-principles reasoning",
    "surfaces a problem, it's already partially analyzed internally",
    "surfaces a problem, it's already partially",
    "already partially processed internally",
    "already partially resolved",
    "when he reports process failures",
    "when she reports process failures",
    # Tension-handling boilerplate (D-078 wave 2)
    "acknowledge both sides rather than",
    "acknowledge both as valid rather than forcing",
    "without forcing resolution",
    "rather than forcing resolution",
    "rather than pushing toward resolution",
    "rather than resolving toward either",
    "hold the tension explicitly rather than resolving",
    "surface which axioms are in play",
    "Behavioral prediction data is insufficient for this subject",
    "Behavioral prediction data remains limited",
    "Behavioral prediction data is insufficient for",
    # Legacy examples (from pre-S68 prompt — may persist in cached outputs)
    "flag it before they find it",
    "they will detect it and trust you less for not catching it first",
    "don't validate intentions without examining follow-through",
    "any gap between stated beliefs and actual behavior is a crisis to surface directly, not rationalize",
    # Emotion example (pre-S68)
    "reflect the reaction back as data — name the pattern, locate it in context, treat the signal as input to analysis rather than the conclusion",
]


def check_prompt_contamination(text, layer_name=""):
    """Check generated text for verbatim prompt example phrases.

    Returns:
        List of contaminated phrases found (empty = clean)
    """
    text_lower = text.lower()
    found = []
    for phrase in PROMPT_EXAMPLE_PHRASES:
        if phrase.lower() in text_lower:
            found.append(phrase)
    return found


def check_provenance_coverage(text, citation_provenance, layer_name, input_count=0):
    """Check that citation provenance has meaningful coverage of the generated output.

    Counts significant claims in the output (bold-header sections, paragraphs)
    and compares against citation count. Logs warnings when coverage is low.

    Args:
        text: Generated layer text
        citation_provenance: List of provenance dicts from Citations API (or None)
        layer_name: Layer name (ANCHORS, CORE, PREDICTIONS)
        input_count: Number of input items (axioms, facts, etc.)

    Returns:
        dict with {claims_in_output, citations_returned, coverage_pct, status}
        status is "GOOD", "LOW", or "EMPTY"
    """
    import re as _re

    if citation_provenance is None:
        return {"claims_in_output": 0, "citations_returned": 0, "coverage_pct": 0, "status": "EMPTY"}

    # Count significant claims in output — bold headers (**NAME**) or substantial paragraphs
    bold_headers = len(_re.findall(r'\*\*[A-Z]', text))
    # Count paragraphs > 80 chars (skip short lines, headers, provenance lines)
    paragraphs = [p.strip() for p in text.split("\n\n") if len(p.strip()) > 80]
    claims_in_output = max(bold_headers, len(paragraphs), 1)

    citations_returned = len(citation_provenance)
    coverage_pct = (citations_returned / claims_in_output * 100) if claims_in_output > 0 else 0

    if citations_returned == 0:
        status = "EMPTY"
    elif coverage_pct < 30:
        status = "LOW"
    else:
        status = "GOOD"

    # Log the result
    status_icon = {"GOOD": "[OK]", "LOW": "[LOW]", "EMPTY": "[EMPTY]"}[status]
    print(f"  {status_icon} Provenance coverage ({layer_name}): {citations_returned} citations / ~{claims_in_output} claims = {coverage_pct:.0f}%")
    if status == "EMPTY":
        print(f"    Citations API returned 0 results for {layer_name}. This layer synthesizes across facts rather than quoting them.")
        print(f"    Vector-based provenance needed for this layer (see: vector provenance generator in roadmap).")
    elif status == "LOW":
        print(f"    Low citation coverage — most claims in {layer_name} are not grounded to specific facts.")

    return {"claims_in_output": claims_in_output, "citations_returned": citations_returned,
            "coverage_pct": coverage_pct, "status": status}


# ===========================================================================
# GENERATION — API-based layer authoring
# ===========================================================================

# A layer that does not fit is refused, never stored cut off mid-claim, so the cap leaves room (it
# was 4096, and nothing checked). A longer reply needs longer than the client's 120 s default.
LAYER_MAX_TOKENS = 8192
LAYER_TIMEOUT_S = 300


class LayerNotWritten(RuntimeError):
    """A layer's model reply was cut off or empty, so there is no layer to store."""


def _truncated(resp):
    return getattr(resp, "stop_reason", None) == "max_tokens"


def generate_layer(layer_name, prompt_text, max_contamination_retries=3):
    """Generate a layer via Anthropic API (Sonnet by default, per D-046).

    Uses centralized api_client for singleton client, retry, and logging.
    Falls back to plain text prompt when citations are not available.
    Includes deterministic contamination check — rejects output that
    contains verbatim prompt example phrases and regenerates.
    """
    from baselayer.api_client import call_api, response_text

    for attempt in range(1 + max_contamination_retries):
        suffix = f" (retry {attempt} — decontaminating)" if attempt > 0 else ""
        print(f"  Generating {layer_name} layer via {LAYER_GENERATION_MODEL}...{suffix}")
        start = time.time()

        messages = [{"role": "user", "content": prompt_text}]
        if attempt > 0:
            # On retry, add explicit decontamination instruction
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": (
                "CONTAMINATION DETECTED: Your output contains phrases copied verbatim from the prompt examples. "
                f"Specifically: {contaminated_phrases}. "
                "Regenerate the ENTIRE layer from scratch using ONLY the input axioms/facts. "
                "Every sentence must be original — derived from the data, not adapted from examples."
            )})

        resp = call_api(
            model=LAYER_GENERATION_MODEL,
            max_tokens=LAYER_MAX_TOKENS,
            timeout=LAYER_TIMEOUT_S,
            messages=messages,
            caller="author_layers.generate",
        )
        if _truncated(resp):
            raise LayerNotWritten(f"the reply was cut off at {LAYER_MAX_TOKENS} tokens")

        text = response_text(resp, caller="author_layers.generate").strip()
        elapsed = time.time() - start
        cost = (resp.usage.input_tokens / 1e6) * 3.00 + (resp.usage.output_tokens / 1e6) * 15.00
        print(f"  Done ({elapsed:.1f}s, {resp.usage.input_tokens} in / {resp.usage.output_tokens} out, ~${cost:.4f})")

        # Deterministic contamination check
        contaminated_phrases = check_prompt_contamination(text, layer_name)
        if not contaminated_phrases:
            return text
        print(f"  WARNING: CONTAMINATION: Found {len(contaminated_phrases)} verbatim prompt phrases in {layer_name} output:")
        for phrase in contaminated_phrases:
            print(f"    - \"{phrase[:80]}...\"" if len(phrase) > 80 else f"    - \"{phrase}\"")

    # Exhausted retries — return with warning
    print(f"  WARNING: {layer_name} still contains prompt contamination after {max_contamination_retries} retry(ies). Manual review needed.")
    return text


# ===========================================================================
# STRUCTURED OUTPUT — schema-constrained layer generation (D-093, S100)
# ===========================================================================
# Uses Anthropic's structured outputs (output_config.format) to guarantee
# deterministic format. The model fills in a JSON schema — content is
# generative, structure is deterministic. No parser needed.
# ===========================================================================

PREDICTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "predictions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Stable ID: P1, P2, etc."},
                    "name": {"type": "string", "description": "Pattern name in UPPERCASE: e.g. CONFIRMATION GATE"},
                    "trigger": {"type": "string", "description": "When [situation]"},
                    "response": {"type": "string", "description": "-> [characteristic response]"},
                    "detection": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "2-3 detection examples from DIFFERENT life domains"
                    },
                    "directive": {"type": "string", "description": "What the AI should do — psychologically precise, actionable"},
                    "false_positive_warning": {"type": "string", "description": "When this pattern appears active but isn't"},
                },
                "required": ["id", "name", "trigger", "response", "detection", "directive", "false_positive_warning"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["predictions"],
    "additionalProperties": False,
}


def generate_layer_structured(layer_name, prompt_text, schema):
    """Generate a layer via structured output (JSON schema constrained decoding).

    The model fills in a JSON schema. Content is generative, structure is
    deterministic. Returns the parsed JSON object, not raw text.
    """
    from baselayer.api_client import get_anthropic_client, logger, response_text

    print(f"  Generating {layer_name} layer via {LAYER_GENERATION_MODEL} (structured output)...")
    start = time.time()

    client = get_anthropic_client()
    resp = client.messages.create(
        model=LAYER_GENERATION_MODEL,
        max_tokens=8000,
        messages=[{"role": "user", "content": prompt_text}],
        output_config={
            "format": {
                "type": "json_schema",
                "schema": schema,
            }
        },
    )

    text = response_text(resp, caller="author_layers.generate_structured").strip()
    elapsed = time.time() - start
    cost = (resp.usage.input_tokens / 1e6) * 3.00 + (resp.usage.output_tokens / 1e6) * 15.00
    print(f"  Done ({elapsed:.1f}s, {resp.usage.input_tokens} in / {resp.usage.output_tokens} out, ~${cost:.4f})")

    parsed = json.loads(text)
    items = parsed.get("predictions", [])
    print(f"  Structured output: {len(items)} predictions")

    return parsed


def render_predictions_to_markdown(parsed: dict) -> str:
    """Render structured predictions JSON to markdown for storage and display."""
    lines = ["## Injectable Block\n"]
    lines.append("# BEHAVIORAL PREDICTIONS LAYER\n")
    lines.append("---\n")

    for pred in parsed.get("predictions", []):
        pid = pred["id"]
        name = pred["name"]
        trigger = pred["trigger"]
        response = pred["response"]
        detection = pred.get("detection", [])
        directive = pred.get("directive", "")
        fp = pred.get("false_positive_warning", "")

        lines.append(f"**{pid} — {name}**")
        lines.append(f"When {trigger} → {response}\n")
        lines.append("Detection:")
        for d in detection:
            lines.append(f"- {d}")
        lines.append(f"\nDirective: {directive}\n")
        lines.append(f"False positive warning: {fp}\n")
        lines.append("---\n")

    return "\n".join(lines)


# ===========================================================================
# CITATIONS API — structured provenance via Anthropic Citations (S57)
# ===========================================================================
# Instead of asking the LLM to self-cite [F-xxx] IDs (unreliable, ~57%
# faithfulness), we pass facts as document content blocks with
# citations.enabled=True. The API returns structured citation objects
# with content_block_location references that map directly back to facts.
#
# Self-citation [F-xxx] in prompts is kept as fallback when citations
# are unavailable (e.g., non-Anthropic models or API issues).
# ===========================================================================


def _adapt_prompt_for_citations(prompt_text):
    """Adapt an authoring prompt for the Citations API path.

    When using the Citations API, facts are provided as document content blocks
    rather than inline in the prompt. This function:
    1. Replaces PROVENANCE instructions (self-citation is unnecessary — API handles it)
    2. Replaces INPUT sections (facts are in the document, not the prompt)
    3. Keeps all other instructions intact (LEXICON IDS, constraints, style, etc.)

    The LEXICON IDS section is preserved because it controls structural formatting
    (A1/C1/P1 naming), which is independent of provenance method.
    """
    # Replace PROVENANCE section — the Citations API handles this automatically.
    # Match the PROVENANCE paragraph(s) and replace with a brief note.
    # Pattern: "PROVENANCE — ..." through the next double-newline or section header
    prompt_text = re.sub(
        r'PROVENANCE\s*—[^\n]*(?:\n(?!(?:LEXICON|Constraints|INPUT|Write the|Rules|ANTI-REDUNDANCY|INCOMPLETENESS|DOMAIN|Do NOT))[^\n]*)*',
        'PROVENANCE is handled automatically — do not include provenance lines in your output.',
        prompt_text,
    )

    # Replace INPUT sections — facts are in the document blocks
    # Anchors: "INPUT — Axioms (each tagged with [F-xxx] for provenance):\n{facts}"
    prompt_text = re.sub(
        r'INPUT\s*—\s*Axioms\s*\([^)]*\):\s*\n\{facts\}',
        'INPUT — The axioms/facts are provided in the document above. Use all of them.',
        prompt_text,
    )
    # Core: "INPUT — Identity-tier facts by type...\n\nBIOGRAPHICAL:\n{biographical}\n\nBEHAVIORAL:..."
    prompt_text = re.sub(
        r'INPUT\s*—\s*Identity-tier facts by type[^\n]*\n+BIOGRAPHICAL:\s*\n\{biographical\}\s*\n+BEHAVIORAL:\s*\n\{behavioral\}\s*\n+POSITIONAL:\s*\n\{positional\}\s*\n+PREFERENCE:\s*\n\{preference\}',
        'INPUT — The identity-tier facts (biographical, behavioral, positional, preference) are provided in the documents above. Use all of them.',
        prompt_text,
    )
    # Predictions: "INPUT — Behavioral identity-tier facts (each tagged with [F-xxx] for provenance):\n{facts}"
    prompt_text = re.sub(
        r'INPUT\s*—\s*Behavioral identity-tier facts\s*\([^)]*\):\s*\n\{facts\}',
        'INPUT — The behavioral identity-tier facts are provided in the document above. Use all of them.',
        prompt_text,
    )

    return prompt_text


def _detect_subject_name(facts):
    """Detect the most common proper-noun subject from fact texts.

    Looks at the 'subject' field of fact dicts (the triple's subject).
    Returns the most common non-generic subject name, or None.
    """
    from collections import Counter
    subjects = Counter()
    for f in facts:
        subj = f.get("subject", "").strip()
        if subj and subj.lower() not in ("user", "i", "me", "self", "they", "he", "she"):
            subjects[subj] += 1
    if subjects:
        name, count = subjects.most_common(1)[0]
        if count >= 3:  # Must appear in at least 3 facts to be the subject
            return name
    return None


def _anonymize_text(text, subject_name):
    """Replace the subject's name with 'this person' in text.

    Handles full name, first name, and last name variants.
    Preserves case structure for readability.
    """
    if not subject_name or not text:
        return text

    # Replace full name first (e.g. "Theodore Roosevelt" -> "this person")
    text = text.replace(subject_name, "this person")

    # Replace name parts (first/last) only if multi-word name
    parts = subject_name.split()
    if len(parts) >= 2:
        for part in parts:
            if len(part) > 3:  # Skip short parts like "Jr", "de", etc.
                # Only replace standalone occurrences (not within other words)
                text = re.sub(r'\b' + re.escape(part) + r'\b', 'this person', text)

    # Clean up double replacements like "this person this person"
    text = re.sub(r'(this person\s*){2,}', 'this person', text)

    return text


def _anonymize_facts(facts, subject_name=None):
    """Anonymize a list of fact dicts by replacing the subject name.

    Detects subject name automatically if not provided.
    Returns (anonymized_facts, subject_name) — facts are copies, originals unchanged.
    """
    if subject_name is None:
        subject_name = _detect_subject_name(facts)
    if not subject_name:
        return facts, None

    anon_facts = []
    for f in facts:
        f_copy = dict(f)
        if "fact_text" in f_copy:
            f_copy["fact_text"] = _anonymize_text(f_copy["fact_text"], subject_name)
        if "formulation" in f_copy:
            f_copy["formulation"] = _anonymize_text(f_copy["formulation"], subject_name)
        if "subject" in f_copy and f_copy["subject"] == subject_name:
            f_copy["subject"] = "this person"
        anon_facts.append(f_copy)

    return anon_facts, subject_name


def _anonymize_anchor_data(data, subject_name=None):
    """Anonymize anchor data (from epistemic_anchors table or raw facts).

    Returns (anonymized_data, subject_name).
    """
    if subject_name is None:
        subject_name = _detect_subject_name(data.get("facts", []))
    if not subject_name:
        return data, None

    anon_data = dict(data)
    anon_facts = []
    for a in data.get("facts", []):
        a_copy = dict(a)
        if "anchor_text" in a_copy:
            a_copy["anchor_text"] = _anonymize_text(a_copy["anchor_text"], subject_name)
        if "fact_text" in a_copy:
            a_copy["fact_text"] = _anonymize_text(a_copy["fact_text"], subject_name)
        if "formulation" in a_copy:
            a_copy["formulation"] = _anonymize_text(a_copy["formulation"], subject_name)
        anon_facts.append(a_copy)
    anon_data["facts"] = anon_facts

    return anon_data, subject_name


def _format_facts_as_document_blocks(facts, max_items=100):
    """Convert a list of fact dicts into document content blocks for the Citations API.

    Each fact becomes a separate text content block within a document source.
    The block index (0-based) maps directly to the fact in the input list.

    Args:
        facts: List of fact dicts with 'id' and 'fact_text' (or 'formulation') keys.
        max_items: Maximum number of facts to include.

    Returns:
        (content_blocks, index_to_fact_id): Tuple of:
          - content_blocks: List of {'type': 'text', 'text': ...} dicts
          - index_to_fact_id: Dict mapping block index (int) -> fact database id (str)
    """
    content_blocks = []
    index_to_fact_id = {}

    for i, f in enumerate(facts[:max_items]):
        text = f.get("fact_text") or f.get("formulation", "")
        fact_id = str(f.get("id", ""))
        # Truncate extremely long facts to avoid token waste
        block_text = text[:300]
        content_blocks.append({"type": "text", "text": block_text})
        if fact_id:
            index_to_fact_id[i] = fact_id

    return content_blocks, index_to_fact_id


def _format_anchors_as_document_blocks(data):
    """Convert anchors data (epistemic_anchors table or raw facts) into document blocks.

    Anchors from the epistemic_anchors table include status notes and source fact IDs
    as part of the block text. Returns the same (content_blocks, index_to_fact_id) tuple.
    """
    content_blocks = []
    index_to_fact_id = {}

    if data["source"] == "epistemic_anchors_table":
        for i, a in enumerate(data["facts"]):
            parts = [f"Anchor #{a['anchor_number']}: {a['anchor_text']}"]
            if a.get("status") == "paused":
                parts.append("[PAUSED — do not include]")
            elif a.get("status") == "confirmed_flagged":
                parts.append("[FLAGGED — user operates from this but is reluctant to fully endorse. Include it as active but note the contested status.]")
            elif a.get("review_notes"):
                parts.append(f"[Note: {a['review_notes'][:100]}]")
            # Map source fact IDs for provenance — anchor rows don't have a single 'id',
            # but they have source_fact_ids. We store the anchor_number as the index key
            # and will handle source_fact_ids separately in _parse_citation_provenance.
            source_ids = a.get("source_fact_ids", "")
            if source_ids:
                parts.append(f"[source facts: {source_ids}]")
                # Store all source fact IDs for this block index
                index_to_fact_id[i] = source_ids  # Comma-separated string
            content_blocks.append({"type": "text", "text": " ".join(parts)})
    else:
        return _format_facts_as_document_blocks(data["facts"])

    return content_blocks, index_to_fact_id


# A claim header at the start of a line: **A1. NAME**, **P2 - NAME**, ### M1 | NAME.
_CLAIM_HEADER = re.compile(r"^[ \t]*(?:#{2,4}[ \t]+\*{0,2}|\*\*)[ \t]*([ACMP]\d+)\b", re.M)


def _parse_citation_provenance(response, index_maps, layer_name):
    """Extract provenance entries from Citations API response objects.

    Walks through all content blocks in the response, finds citations with
    content_block_location type, and maps block indices back to fact IDs. A cited passage
    belongs to the claim whose header (**A1. NAME**) precedes it; the passages of one claim
    make one entry. A passage before the first header belongs to no claim and gives no entry.
    (Numbering the cited passages instead, as this did, filed the second passage of A1 under
    A2.) Only a response with no claim header at all is numbered by passage.

    Args:
        response: Anthropic API response object with .content blocks.
        index_maps: List of (document_index, index_to_fact_id) tuples, one per
                    document in the request. For single-document requests, this
                    is [(0, {block_idx: fact_id, ...})].
        layer_name: Layer name for claim_id prefixing.

    Returns:
        List of dicts: [{claim_id, claim_text, fact_ids}] matching the format
        expected by store_provenance().
    """
    # Build a lookup: document_index -> index_to_fact_id
    doc_lookup = {doc_idx: idx_map for doc_idx, idx_map in index_maps}

    # Walk response content blocks, collect citations per text segment
    # The response has multiple text blocks, each potentially with citations.
    # We group citations by the text they annotate.
    claim_counter = 0
    prefix_map = {
        "ANCHORS": "A",
        "CORE": "C",
        "PREDICTIONS": "P",
    }
    prefix = prefix_map.get(layer_name, "X")

    text_blocks = [b for b in response.content if b.type == "text"]
    labelled = bool(_CLAIM_HEADER.search("".join(b.text for b in text_blocks)))

    results, by_claim, so_far = [], {}, ""
    for block in text_blocks:
        so_far += block.text
        citations = getattr(block, "citations", None)
        if not citations:
            continue

        # Collect fact IDs from all citations on this text block
        fact_ids = []
        for citation in citations:
            if citation.type != "content_block_location":
                continue
            doc_idx = citation.document_index
            idx_map = doc_lookup.get(doc_idx, {})
            # The citation covers blocks from start_block_index to end_block_index (exclusive).
            # Typically each fact is one block, so start == the fact index.
            for block_idx in range(citation.start_block_index, citation.end_block_index):
                raw_id = idx_map.get(block_idx, "")
                if not raw_id:
                    continue
                # Handle comma-separated source_fact_ids from anchors
                if "," in str(raw_id):
                    for part in str(raw_id).split(","):
                        part = part.strip()
                        if part:
                            fact_ids.append(part)
                else:
                    fact_ids.append(str(raw_id))

        if not fact_ids:
            continue
        if labelled:
            headers = _CLAIM_HEADER.findall(so_far)
            if not headers:
                continue
            claim_id = headers[-1]
        else:
            claim_counter += 1
            claim_id = f"{prefix}{claim_counter}"
        entry = by_claim.get(claim_id)
        if entry is None:
            entry = by_claim[claim_id] = {
                "claim_id": claim_id,
                "claim_text": block.text.strip()[:120],   # a short excerpt
                "fact_ids": [],
            }
            results.append(entry)
        entry["fact_ids"] = list(dict.fromkeys(entry["fact_ids"] + fact_ids))  # dedupe, in order

    return results


def generate_layer_with_citations(layer_name, prompt_text, document_blocks,
                                   index_to_fact_id, document_title="Identity Facts"):
    """Generate a layer via Anthropic Citations API for structured provenance.

    Sends facts as document content blocks with citations.enabled=True. The API
    returns structured citation objects that map generated text back to specific
    input facts — far more reliable than LLM self-citation.

    Falls back to generate_layer() (plain text, self-citation) if the Citations
    API call fails.

    Args:
        layer_name: Layer name (ANCHORS, CORE, PREDICTIONS).
        prompt_text: The authoring prompt (without facts — facts are in the document).
        document_blocks: List of {'type': 'text', 'text': ...} content blocks.
        index_to_fact_id: Dict mapping block index -> fact database id.
        document_title: Title for the document source.

    Returns:
        (text, citation_provenance): Tuple of generated text and list of provenance
        entries from the Citations API. citation_provenance is None if citations
        failed and we fell back to plain text.
    """
    from baselayer.api_client import get_anthropic_client, logger

    print(f"  Generating {layer_name} layer via {LAYER_GENERATION_MODEL} (Citations API)...")
    start = time.time()

    client = get_anthropic_client()

    # Build the message with document + prompt as separate content blocks
    user_content = [
        {
            "type": "document",
            "source": {
                "type": "content",
                "content": document_blocks,
            },
            "title": document_title,
            "citations": {"enabled": True},
        },
        {
            "type": "text",
            "text": prompt_text,
        },
    ]

    try:
        resp = client.messages.create(
            model=LAYER_GENERATION_MODEL,
            max_tokens=LAYER_MAX_TOKENS,
            timeout=LAYER_TIMEOUT_S,
            # through the per-model filter: a 5-generation model returns 400 on temperature
            **extraction_sampling_kwargs(LAYER_GENERATION_MODEL, 0),
            messages=[{"role": "user", "content": user_content}],
        )
        if _truncated(resp):
            raise LayerNotWritten(f"the reply was cut off at {LAYER_MAX_TOKENS} tokens")

        # Extract text from response (may have multiple text blocks with citations)
        text_parts = []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
        text = "".join(text_parts).strip()

        elapsed = time.time() - start
        cost = (resp.usage.input_tokens / 1e6) * 3.00 + (resp.usage.output_tokens / 1e6) * 15.00
        print(f"  Done ({elapsed:.1f}s, {resp.usage.input_tokens} in / {resp.usage.output_tokens} out, ~${cost:.4f})")

        # Parse citation provenance from the response
        index_maps = [(0, index_to_fact_id)]
        citation_provenance = _parse_citation_provenance(resp, index_maps, layer_name)
        citation_count = sum(len(e["fact_ids"]) for e in citation_provenance)
        print(f"  Citations API: {len(citation_provenance)} claims, {citation_count} fact references")

        # Provenance coverage check
        coverage = check_provenance_coverage(text, citation_provenance, layer_name,
                                             input_count=len(document_blocks))

        # Deterministic contamination check
        contaminated = check_prompt_contamination(text, layer_name)
        if contaminated:
            print(f"  WARNING: CONTAMINATION in {layer_name} (citations path): {len(contaminated)} verbatim prompt phrases found")
            for phrase in contaminated:
                print(f"    - \"{phrase[:80]}\"")
            print(f"  Falling back to non-citations path for decontamination retry...")
            return None, None  # Forces fallback to generate_layer() which has retry logic

        return text, citation_provenance

    except Exception as e:
        elapsed = time.time() - start
        print(f"  WARNING: Citations API failed ({elapsed:.1f}s): {e}", file=sys.stderr)
        print(f"  Caller should fall back to self-citation path.", file=sys.stderr)
        return None, None


def generate_layer_with_citations_multi_doc(layer_name, prompt_text, documents):
    """Generate a layer with multiple documents (for CORE layer's fact types).

    Each fact type (biographical, behavioral, etc.) becomes a separate document
    so citation objects reference the correct fact group.

    Args:
        layer_name: Layer name.
        prompt_text: The authoring prompt.
        documents: List of (title, document_blocks, index_to_fact_id) tuples.

    Returns:
        (text, citation_provenance) tuple.
    """
    from baselayer.api_client import get_anthropic_client, logger

    print(f"  Generating {layer_name} layer via {LAYER_GENERATION_MODEL} (Citations API, {len(documents)} documents)...")
    start = time.time()

    client = get_anthropic_client()

    # Build user content with multiple documents + prompt
    # Track actual API document index (skipping empty documents)
    user_content = []
    index_maps = []
    actual_doc_idx = 0
    for title, blocks, idx_map in documents:
        if not blocks:
            continue
        user_content.append({
            "type": "document",
            "source": {
                "type": "content",
                "content": blocks,
            },
            "title": title,
            "citations": {"enabled": True},
        })
        index_maps.append((actual_doc_idx, idx_map))
        actual_doc_idx += 1

    user_content.append({
        "type": "text",
        "text": prompt_text,
    })

    try:
        resp = client.messages.create(
            model=LAYER_GENERATION_MODEL,
            max_tokens=LAYER_MAX_TOKENS,
            timeout=LAYER_TIMEOUT_S,
            # through the per-model filter: a 5-generation model returns 400 on temperature
            **extraction_sampling_kwargs(LAYER_GENERATION_MODEL, 0),
            messages=[{"role": "user", "content": user_content}],
        )
        if _truncated(resp):
            raise LayerNotWritten(f"the reply was cut off at {LAYER_MAX_TOKENS} tokens")

        text_parts = []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
        text = "".join(text_parts).strip()

        elapsed = time.time() - start
        cost = (resp.usage.input_tokens / 1e6) * 3.00 + (resp.usage.output_tokens / 1e6) * 15.00
        print(f"  Done ({elapsed:.1f}s, {resp.usage.input_tokens} in / {resp.usage.output_tokens} out, ~${cost:.4f})")

        citation_provenance = _parse_citation_provenance(resp, index_maps, layer_name)
        citation_count = sum(len(e["fact_ids"]) for e in citation_provenance)
        print(f"  Citations API: {len(citation_provenance)} claims, {citation_count} fact references")

        # Provenance coverage check
        total_blocks = sum(len(idx_map) for _, idx_map in index_maps)
        check_provenance_coverage(text, citation_provenance, layer_name,
                                  input_count=total_blocks)

        return text, citation_provenance

    except Exception as e:
        elapsed = time.time() - start
        print(f"  WARNING: Citations API failed ({elapsed:.1f}s): {e}", file=sys.stderr)
        print(f"  Caller should fall back to self-citation path.", file=sys.stderr)
        return None, None


def format_facts_for_prompt(facts, max_items=100, include_ids=True):
    """Format a list of fact dicts as numbered lines for prompt injection.

    When include_ids=True, each line includes the fact's database ID as [F-xxx]
    so the LLM can cite provenance in its output. This enables authoring-time
    provenance tracing (S56).
    """
    lines = []
    for i, f in enumerate(facts[:max_items]):
        text = f.get("fact_text") or f.get("formulation", "")
        fact_id = f.get("id", "")
        if include_ids and fact_id:
            lines.append(f"{i+1}. [F-{fact_id}] {text[:200]}")
        else:
            lines.append(f"{i+1}. {text[:200]}")
    return "\n".join(lines)


def parse_provenance_from_layer(layer_name, layer_text):
    """Parse provenance citations from generated layer text.

    Extracts lexicon IDs (A1, P2, C3, M1) and provenance lines
    (provenance: [F-xxx, F-yyy]) from the LLM output.

    Returns list of dicts: [{claim_id, claim_text, fact_ids}]
    """
    results = []
    lines = layer_text.split("\n")
    current_claim_id = None
    current_claim_text = None

    # Pattern for claim headers. Two shapes ship in this repo and both must parse:
    #   bold:    **A1. NAME**                (static self-citation format)
    #   heading: ## A1 NAME / ## A1 — NAME   (distillation render_claims, static v4)
    # This mirrors parse_claims_from_layer's structural pattern in verify_provenance.py
    # so the two parsers cannot disagree about what a claim header is. The old
    # bold-only pattern parsed nothing on distillation output, which made
    # verify_claims a silent no-op there ("no questions generated" is also what a
    # healthy empty layer returns).
    id_pattern = re.compile(r'(?:\*\*|#{2,4}\s+)([APCM]\d+)[^A-Za-z0-9\n]+(.+?)(?:\*\*|$)')
    # Pattern for provenance lines: provenance: [F-xxx, F-yyy]
    prov_pattern = re.compile(r'provenance:\s*\[([^\]]+)\]', re.IGNORECASE)

    for line in lines:
        # Check for lexicon ID
        id_match = id_pattern.search(line)
        if id_match:
            current_claim_id = id_match.group(1)
            current_claim_text = id_match.group(2).strip()
            # render_claims appends "(CONTESTED)" to the header line; it is a
            # flag on the claim, not part of the claim name.
            current_claim_text = re.sub(r'\s*\(CONTESTED\)\s*$', '', current_claim_text)

        # Check for provenance line
        prov_match = prov_pattern.search(line)
        if prov_match and current_claim_id:
            raw_ids = prov_match.group(1)
            # Parse fact IDs: F-xxx or just xxx
            fact_ids = []
            for part in raw_ids.split(","):
                part = part.strip()
                if part.startswith("F-"):
                    fact_ids.append(part[2:])  # Strip "F-" prefix
                elif part:
                    fact_ids.append(part)

            results.append({
                "claim_id": current_claim_id,
                "claim_text": current_claim_text,
                "fact_ids": fact_ids,
            })

    return results


def store_provenance(conn, layer_name, provenance_entries, layer_version=None,
                     cycle_id=None, link_method="authoring"):
    """Store parsed provenance entries in the database.

    Creates the table if it doesn't exist (for backward compatibility).

    Args:
        conn: SQLite connection.
        layer_name: Layer name (ANCHORS, CORE, PREDICTIONS).
        provenance_entries: List of dicts from parse_provenance_from_layer().
        layer_version: Optional version string (e.g. "v4").
        cycle_id: Optional cycle identifier (e.g. "gen3").
        link_method: How the link was established. 'authoring' = LLM self-citation,
                     'vector' = embedding proximity post-authoring.
    """
    # Ensure table exists (safety net — canonical schema lives in init_database.py)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS layer_claim_provenance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            layer_name TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            claim_text TEXT,
            fact_id TEXT,
            link_method TEXT DEFAULT 'authoring',
            similarity_score REAL,
            rank_in_claim INTEGER,
            layer_version TEXT,
            cycle_id TEXT,
            created_at REAL,
            FOREIGN KEY (fact_id) REFERENCES memory_facts(id)
        )
    """)

    # Clear previous provenance for this layer+method combination
    # (authoring entries are replaced separately from vector entries)
    conn.execute(
        "DELETE FROM layer_claim_provenance WHERE layer_name = ? AND link_method = ?",
        (layer_name, link_method)
    )

    # Insert new entries
    now = time.time()
    inserted = 0
    for entry in provenance_entries:
        for rank, fact_id in enumerate(entry["fact_ids"], 1):
            conn.execute("""
                INSERT INTO layer_claim_provenance
                (layer_name, claim_id, claim_text, fact_id, link_method,
                 rank_in_claim, layer_version, cycle_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                layer_name,
                entry["claim_id"],
                entry["claim_text"],
                fact_id,
                link_method,
                rank,
                layer_version,
                cycle_id,
                now,
            ))
            inserted += 1

    conn.commit()
    return inserted


def _resolve_inter_axiom_conflicts(conn):
    """Derive inter-axiom conflict guidance from the user's actual anchors.

    Always instructs the LLM to identify tensions from the anchors themselves.
    No hardcoded user-specific content.
    """
    try:
        anchors = conn.execute(
            "SELECT anchor_text FROM epistemic_anchors WHERE status != 'paused' ORDER BY anchor_number"
        ).fetchall()
        if not anchors or len(anchors) < 2:
            return "(No inter-axiom conflicts established yet. Generate the layer without conflict resolution directives.)"
        return "(Identify any tensions between the axioms above. Where two axioms could pull in opposite directions, note how the person would likely resolve that tension based on the evidence.)"
    except Exception as e:
        print(f"  WARNING: inter-axiom conflict resolution failed: {e}", file=sys.stderr)
    return "(No inter-axiom conflicts established yet. Generate the layer without conflict resolution directives.)"


def _clear_layer_provenance(layer_name):
    """Drop every link of a layer that is being replaced: cited, self-cited and nearest-fact
    (the last are rebuilt below or by the traceability step)."""
    with contextlib.closing(get_db()) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND "
                        "name = 'layer_claim_provenance'").fetchone():
            conn.execute("DELETE FROM layer_claim_provenance WHERE layer_name = ? AND "
                         "link_method IN ('citation_api', 'authoring', 'vector')", (layer_name,))
            conn.commit()


def generate_anchors(conn, use_citations=True):
    """Generate ANCHORS layer. Uses Citations API by default, falls back to self-citation.

    Args:
        conn: SQLite connection.
        use_citations: If True, attempt Citations API. If False, use self-citation only.

    Returns:
        text (str) when use_citations=False or citations fail.
        (text, citation_provenance) tuple when use_citations=True and citations succeed.
        citation_provenance is a list of dicts or None.
    """
    data = retrieve_anchors_facts(conn)
    if data["count"] == 0:
        print("  No anchor facts found (need identity-tier conviction-depth facts).")
        print("  Run: baselayer stats  to check fact distribution.")
        print("  In the simplified pipeline, facts are routed to layers by predicate type (no tiering step needed).")
        return None

    # Anonymize to prevent pre-training pattern matching (S68)
    anon_data, subject_name = _anonymize_anchor_data(data)
    if subject_name:
        print(f"  Anonymized: '{subject_name}' -> 'this person'")

    conflicts = _resolve_inter_axiom_conflicts(conn)
    if subject_name:
        conflicts = _anonymize_text(conflicts, subject_name)
    pronouns = _get_user_pronouns()
    profile = generate_data_profile(conn)

    # Citations API path
    if use_citations:
        doc_blocks, idx_map = _format_anchors_as_document_blocks(anon_data)
        if doc_blocks:
            # Build prompt without inline facts
            cite_prompt = _adapt_prompt_for_citations(ANCHORS_PROMPT)
            cite_prompt = cite_prompt.replace("{conflicts}", conflicts).replace("{pronouns}", pronouns).replace("{data_profile}", profile)
            text, citation_prov = generate_layer_with_citations(
                "ANCHORS", cite_prompt, doc_blocks, idx_map,
                document_title="Epistemic Anchor Facts",
            )
            if text:  # Citations succeeded
                return text, citation_prov
            # Citations failed — fall through to self-citation
            print("  Falling back to self-citation path...")

    # Self-citation fallback path (original behavior)
    if anon_data["source"] == "epistemic_anchors_table":
        lines = []
        for i, a in enumerate(anon_data["facts"]):
            status_note = ""
            if a.get("status") == "paused":
                status_note = " [PAUSED — do not include]"
            elif a.get("status") == "confirmed_flagged":
                notes = a.get("review_notes", "")
                status_note = f" [FLAGGED — user operates from this but is reluctant to fully endorse. Include it as active but note the contested status.]"
            elif a.get("review_notes"):
                status_note = f" [Note: {a['review_notes'][:100]}]"
            # Include source fact IDs for provenance tracing (S56)
            source_ids = a.get("source_fact_ids", "")
            if source_ids:
                status_note += f" [source facts: {source_ids}]"
            lines.append(f"{i+1}. Anchor #{a['anchor_number']}: {a['anchor_text']}{status_note}")
        facts_text = "\n".join(lines)
    else:
        facts_text = format_facts_for_prompt(anon_data["facts"])

    prompt = ANCHORS_PROMPT.replace("{facts}", facts_text).replace("{conflicts}", conflicts).replace("{pronouns}", pronouns).replace("{data_profile}", profile)
    text = generate_layer("ANCHORS", prompt)
    if use_citations:
        return text, None  # Citations were requested but fell through
    return text


def generate_core(conn, use_citations=True):
    """Generate CORE layer. Uses Citations API by default, falls back to self-citation.

    For the CORE layer, facts are grouped by type (biographical, behavioral, positional,
    preference). With the Citations API, each type becomes a separate document so
    citation objects correctly reference the source fact group.
    """
    data = retrieve_core_facts(conn)
    if data["count"] == 0:
        print("  No core facts found (need identity-tier biographical/behavioral facts).")
        print("  Run: baselayer stats  to check fact distribution.")
        print("  In the simplified pipeline, facts are routed to layers by predicate type (no tiering step needed).")
        return None

    # Anonymize to prevent pre-training pattern matching (S68)
    # Detect subject name from all facts, then anonymize per-type
    all_facts = []
    for facts_list in data.get("facts_by_type", {}).values():
        all_facts.extend(facts_list)
    subject_name = _detect_subject_name(all_facts)
    if subject_name:
        print(f"  Anonymized: '{subject_name}' -> 'this person'")

    by_type = {}
    for fact_type, facts_list in data["facts_by_type"].items():
        anon_facts, _ = _anonymize_facts(facts_list, subject_name)
        by_type[fact_type] = anon_facts

    pronouns = _get_user_pronouns()
    profile = generate_data_profile(conn)

    # Citations API path — multiple documents (one per fact type)
    if use_citations:
        documents = []
        for fact_type in ["biographical", "behavioral", "positional", "preference"]:
            facts = by_type.get(fact_type, [])
            if facts:
                blocks, idx_map = _format_facts_as_document_blocks(facts)
                documents.append((f"{fact_type.title()} Facts", blocks, idx_map))

        if documents:
            cite_prompt = _adapt_prompt_for_citations(CORE_PROMPT)
            cite_prompt = cite_prompt.replace("{pronouns}", pronouns).replace("{data_profile}", profile)
            text, citation_prov = generate_layer_with_citations_multi_doc(
                "CORE", cite_prompt, documents,
            )
            if text:  # Citations succeeded
                return text, citation_prov
            # Citations failed — fall through to self-citation
            print("  Falling back to self-citation path...")

    # Self-citation fallback path (original behavior)
    prompt = CORE_PROMPT.replace(
        "{biographical}", format_facts_for_prompt(by_type.get("biographical", []))
    ).replace(
        "{behavioral}", format_facts_for_prompt(by_type.get("behavioral", []))
    ).replace(
        "{positional}", format_facts_for_prompt(by_type.get("positional", []))
    ).replace(
        "{preference}", format_facts_for_prompt(by_type.get("preference", []))
    ).replace("{pronouns}", pronouns).replace("{data_profile}", profile)
    text = generate_layer("CORE", prompt)
    if use_citations:
        return text, None
    return text


def generate_predictions(conn, use_citations=True):
    """Generate PREDICTIONS layer. Uses Citations API by default, falls back to self-citation."""
    data = retrieve_predictions_facts(conn)
    if data["count"] == 0:
        print("  No prediction facts found (need identity-tier behavioral facts).")
        print("  This is normal for thin datasets — ANCHORS and CORE may be sufficient.")
        return None

    # Anonymize to prevent pre-training pattern matching (S68)
    anon_facts, subject_name = _anonymize_facts(data["facts"])
    if subject_name:
        print(f"  Anonymized: '{subject_name}' -> 'this person'")

    pronouns = _get_user_pronouns()
    profile = generate_data_profile(conn)

    # S53/S67: Detect single-domain corpus from fact content (not source metadata)
    is_single_domain, domain_desc = _detect_corpus_type(conn, facts=data["facts"])

    # Citations API path
    if use_citations:
        doc_blocks, idx_map = _format_facts_as_document_blocks(anon_facts)
        if doc_blocks:
            if is_single_domain:
                print(f"  Single-domain corpus detected: {domain_desc}")
                print(f"  Using scenario-specific predictions prompt (S53 fix)")
                cite_prompt = _adapt_prompt_for_citations(PREDICTIONS_SINGLE_DOMAIN_PROMPT)
                cite_prompt = cite_prompt.replace("{domain_description}", domain_desc).replace("{pronouns}", pronouns).replace("{data_profile}", profile)
            else:
                cite_prompt = _adapt_prompt_for_citations(PREDICTIONS_PROMPT)
                cite_prompt = cite_prompt.replace("{pronouns}", pronouns).replace("{data_profile}", profile)

            text, citation_prov = generate_layer_with_citations(
                "PREDICTIONS", cite_prompt, doc_blocks, idx_map,
                document_title="Behavioral Identity Facts",
            )
            if text:  # Citations succeeded
                return text, citation_prov
            # Citations failed — fall through to self-citation
            print("  Falling back to self-citation path...")

    # Self-citation fallback path (original behavior)
    facts_text = format_facts_for_prompt(anon_facts)
    if is_single_domain:
        print(f"  Single-domain corpus detected: {domain_desc}")
        print(f"  Using scenario-specific predictions prompt (S53 fix)")
        prompt = PREDICTIONS_SINGLE_DOMAIN_PROMPT.replace(
            "{facts}", facts_text
        ).replace("{domain_description}", domain_desc).replace("{pronouns}", pronouns).replace("{data_profile}", profile)
    else:
        prompt = PREDICTIONS_PROMPT.replace("{facts}", facts_text).replace("{pronouns}", pronouns).replace("{data_profile}", profile)

    # Try structured output first (D-093) — deterministic format, no parser needed
    try:
        parsed = generate_layer_structured("PREDICTIONS", prompt, PREDICTIONS_SCHEMA)
        text = render_predictions_to_markdown(parsed)
        print(f"  Structured output: {len(parsed.get('predictions', []))} predictions (parser-free)")
        if use_citations:
            return text, None
        return text
    except Exception as e:
        print(f"  Structured output failed ({e}), falling back to free-form...")
        text = generate_layer("PREDICTIONS", prompt)
        if use_citations:
            return text, None
        return text


# ===========================================================================
# FILE I/O — layer storage and reading
# ===========================================================================

def _get_next_version(layer_name):
    """Determine next version number for a layer from history directory.

    Versioning scheme (D-053):
      - Authoring cycle = vN (v1, v2, v3...) — new cycle when user re-runs author
      - Generation within cycle = genM or regenM — iteration within one cycle
      - History file: {layer}_v{N}_{gen|regen}{M}_{timestamp}.md
    """
    history_dir = IDENTITY_LAYERS_DIR / "history"
    if not history_dir.exists():
        return 1, 1  # First ever generation: v1, gen1

    import glob
    prefix = layer_name.lower()
    existing = sorted(history_dir.glob(f"{prefix}_v*_*.md"))

    if not existing:
        return 1, 1

    # Find highest version number
    max_version = 0
    max_gen = 0
    for f in existing:
        name = f.stem  # e.g. "anchors_v2_gen3_20260225_154500"
        parts = name.split("_")
        for part in parts:
            if part.startswith("v") and part[1:].isdigit():
                v = int(part[1:])
                if v > max_version:
                    max_version = v
                    max_gen = 0  # Reset gen counter for new version
            if part.startswith("gen") and part[3:].isdigit():
                g = int(part[3:])
                max_gen = max(max_gen, g)
            if part.startswith("regen") and part[5:].isdigit():
                g = int(part[5:])
                max_gen = max(max_gen, g)

    return max(max_version, 1), max_gen + 1


def store_layer(layer_name, text, file_path, metadata_lines=None, is_regen=False,
                citation_provenance=None):
    """
    Store a generated layer as a markdown file.
    D-053: Also saves a versioned copy to history/ for identity evolution tracking.
    S56: Also parses and stores provenance citations from the generated text.
    S57: When citation_provenance is provided (from Citations API), uses that
         instead of parsing self-citations from text. Both methods stored with
         their respective link_method tags.

    Args:
        layer_name: Layer name (ANCHORS, CORE, PREDICTIONS).
        text: Generated layer text.
        file_path: Path to write the deployed layer file.
        metadata_lines: Optional list of metadata strings for the file header.
        is_regen: Whether this is a regeneration (affects version labeling).
        citation_provenance: Optional list of provenance dicts from Citations API.
            When provided, stored with link_method='citation_api'. Text-based
            self-citation parsing is still attempted as a secondary source.

    Format:
      # LAYER_NAME Layer vN — Description
      # metadata lines...
      ---
      ## Injectable Block
      [text]
    """
    IDENTITY_LAYERS_DIR.mkdir(parents=True, exist_ok=True)

    descriptions = {
        "ANCHORS": "Epistemic Axioms",
        "CORE": "Communication & Operating Guide",
        "PREDICTIONS": "Behavioral Predictions",
    }

    version, gen_num = _get_next_version(layer_name)
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    timestamp_file = datetime.now().strftime('%Y%m%d_%H%M%S')
    gen_label = f"regen{gen_num}" if is_regen else f"gen{gen_num}"

    # S98 Phase 7: YAML frontmatter (machine-parseable) replaces comment header
    import re
    # Count items in the generated text
    item_pattern = {"ANCHORS": r'\*\*A\d+', "CORE": r'\*\*[MC]\d+', "PREDICTIONS": r'\*\*P\d+'}
    item_count = len(re.findall(item_pattern.get(layer_name, r'\*\*[A-Z]\d+'), text))

    provenance_method = "citation_api" if citation_provenance is not None else "self_citation"
    input_info = ""
    if metadata_lines:
        for m in metadata_lines:
            if "Input:" in m or "input:" in m.lower():
                input_info = m.split(":", 1)[-1].strip()
                break

    frontmatter_lines = [
        "---",
        f"layer: {layer_name.lower()}",
        f"description: {descriptions.get(layer_name, '')}",
        f"generated: {timestamp}",
        f"version: v{version} {gen_label}",
        f"model: {LAYER_GENERATION_MODEL}",
        f"provenance: {provenance_method}",
        f"item_count: {item_count}",
    ]
    if input_info:
        frontmatter_lines.append(f"input: {input_info}")
    frontmatter_lines.extend(_coverage_gap_lines(file_path, layer_name))
    frontmatter_lines.append("---")

    content = "\n".join(frontmatter_lines) + "\n\n## Injectable Block\n\n" + text + "\n"

    # Write deployed version
    file_path.write_text(content, encoding="utf-8")
    print(f"  Stored: {file_path} (v{version} {gen_label})")

    # D-053: Write versioned copy to history/
    history_dir = IDENTITY_LAYERS_DIR / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    history_file = history_dir / f"{layer_name.lower()}_v{version}_{gen_label}_{timestamp_file}.md"
    history_file.write_text(content, encoding="utf-8")
    print(f"  History: {history_file}")

    # The links below describe the text just written. Those of the version it replaces go
    # first, whatever this one has: a layer with no citations used to keep the old ones, and
    # `provenance` and trace_claim showed them under the new claims.
    _clear_layer_provenance(layer_name)

    # S57: Store Citation API provenance (primary, structured)
    if citation_provenance:
        try:
            with contextlib.closing(get_db()) as conn:
                inserted = store_provenance(
                    conn, layer_name, citation_provenance,
                    layer_version=f"v{version}",
                    cycle_id=f"{gen_label}",
                    link_method="citation_api",
                )
                print(f"  Provenance (citation_api): {len(citation_provenance)} claims, {inserted} fact links stored")
        except Exception as e:
            print(f"  WARNING: Citation API provenance storage failed: {e}", file=sys.stderr)

    # S56: Parse and store self-citation provenance (fallback/supplementary)
    provenance_entries = parse_provenance_from_layer(layer_name, text)
    if provenance_entries:
        try:
            with contextlib.closing(get_db()) as conn:
                inserted = store_provenance(
                    conn, layer_name, provenance_entries,
                    layer_version=f"v{version}",
                    cycle_id=f"{gen_label}",
                    link_method="authoring",
                )
                print(f"  Provenance (authoring): {len(provenance_entries)} claims, {inserted} fact links stored")
        except Exception as e:
            print(f"  WARNING: Authoring provenance storage failed: {e}", file=sys.stderr)

    # S68: Auto-generate vector provenance when citation_api returns empty.
    # ANCHORS/PREDICTIONS synthesize across facts (don't quote), so citation_api
    # returns 0 results. Vector provenance fills that gap by embedding claims
    # and finding the closest facts in ChromaDB.
    has_citation_provenance = bool(citation_provenance)
    if not has_citation_provenance:
        try:
            from baselayer.verify_provenance import generate_vector_provenance
            print(f"  No citation_api provenance — generating vector provenance for {layer_name}...")
            vector_results = generate_vector_provenance(layer_name)
            if not vector_results:
                print(f"  WARNING: Vector provenance also empty for {layer_name}. Check ChromaDB embeddings.")
        except Exception as e:
            print(f"  WARNING: Vector provenance generation failed: {e}", file=sys.stderr)

    return file_path


def read_injectable_block(file_path):
    """
    Read the injectable block from a layer file.

    Returns the text below '## Injectable Block', stripping gap analysis
    comment lines (# lines) that are metadata, not injectable content.
    """
    if not file_path.exists():
        return None

    content = file_path.read_text(encoding="utf-8")

    # Find the injectable block marker
    marker = "## Injectable Block"
    idx = content.find(marker)
    if idx < 0:
        # Try just reading everything below ---
        sep_idx = content.find("\n---\n")
        if sep_idx >= 0:
            return content[sep_idx + 5:].strip()
        return content.strip()

    # Return everything after the marker, stripping gap analysis comments
    block_start = idx + len(marker)
    block = content[block_start:].strip()

    # Strip comment lines (# ...) — these are gap analysis metadata, not injectable content
    lines = block.split("\n")
    injectable_lines = [line for line in lines if not line.strip().startswith("# ")]
    return "\n".join(injectable_lines).strip()


def read_all_layers():
    """Read all three injectable blocks. Returns dict with layer contents."""
    return {
        "anchors": read_injectable_block(ANCHORS_LAYER_FILE),
        "core": read_injectable_block(CORE_LAYER_FILE),
        "predictions": read_injectable_block(PREDICTIONS_LAYER_FILE),
    }


# ===========================================================================
# MAIN
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Three-Layer Specification Authoring Pipeline (D-043)"
    )
    parser.add_argument("--retrieve", type=str, metavar="LAYER",
                        choices=["anchors", "core", "predictions", "all"],
                        help="Retrieve and display facts for a layer")
    parser.add_argument("--generate", type=str, metavar="LAYER",
                        choices=["anchors", "core", "predictions", "all"],
                        help="Generate a layer via API")
    parser.add_argument("--show", type=str, metavar="LAYER",
                        choices=["anchors", "core", "predictions", "all"],
                        help="Show current injectable block for a layer")
    parser.add_argument("--brief", action="store_true",
                        help="Show assembled three-layer specification")
    parser.add_argument("--no-citations", action="store_true",
                        help="Disable Citations API — use self-citation [F-xxx] fallback only")
    parser.add_argument("--store", type=str, nargs=2, metavar=("LAYER", "FILE"),
                        help="Store a manually authored layer from a text file")
    args = parser.parse_args()

    if args.retrieve:
        with contextlib.closing(get_db()) as conn:
            layers = [args.retrieve] if args.retrieve != "all" else ["anchors", "core", "predictions"]
            for layer in layers:
                if layer == "anchors":
                    display_anchors(retrieve_anchors_facts(conn))
                elif layer == "core":
                    display_core(retrieve_core_facts(conn))
                elif layer == "predictions":
                    display_predictions(retrieve_predictions_facts(conn))
        return

    if args.generate:
        # S98 gate: block if extraction incomplete
        # Uses extraction_log count vs extractable conversations (not all — document mode has 1-msg convos)
        with contextlib.closing(get_db()) as _gate_conn:
            extracted = _gate_conn.execute("SELECT COUNT(*) FROM extraction_log").fetchone()[0]
            # Count conversations that have facts — if extraction ran, there should be facts
            has_facts = _gate_conn.execute("SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL").fetchone()[0]
            if has_facts == 0:
                print(f"\nError: No facts extracted yet. Run extraction first.")
                print(f"Set BASELAYER_SKIP_EXTRACTION_GATE=1 to override.")
                if not os.environ.get("BASELAYER_SKIP_EXTRACTION_GATE"):
                    sys.exit(1)

        with contextlib.closing(get_db()) as conn:
            layers = [args.generate] if args.generate != "all" else ["anchors", "core", "predictions"]
            use_citations = not getattr(args, 'no_citations', False)

            generated_texts = {}
            not_written = {}

            def text_of(layer, generate):
                """(text, provenance) of one layer; (None, None) when it has no facts to rest
                on. A failed layer is recorded and the others are still authored."""
                try:
                    result = generate(conn, use_citations=use_citations)
                except Exception as e:
                    print(f"  ERROR: {layer.upper()} was not written: {type(e).__name__}: {e}")
                    not_written[layer] = str(e) or type(e).__name__
                    return None, None
                text, prov = result if isinstance(result, tuple) else (result, None)
                if result is not None and not (text or "").strip():
                    not_written[layer] = "the model returned no text"
                    return None, None
                return text, prov

            for layer in layers:
                print(f"\n{'='*60}")
                print(f"  Generating {layer.upper()} layer")
                print(f"{'='*60}")

                if layer == "anchors":
                    data = retrieve_anchors_facts(conn)
                    text, cite_prov = text_of(layer, generate_anchors)
                    if text:
                        generated_texts[layer] = text
                        store_layer("ANCHORS", text, ANCHORS_LAYER_FILE,
                                    [f"Input: {data['count']} {data['source']}"],
                                    citation_provenance=cite_prov)
                elif layer == "core":
                    data = retrieve_core_facts(conn)
                    text, cite_prov = text_of(layer, generate_core)
                    if text:
                        generated_texts[layer] = text
                        store_layer("CORE", text, CORE_LAYER_FILE,
                                    [f"Input: {data['count']} identity-tier facts"],
                                    citation_provenance=cite_prov)
                elif layer == "predictions":
                    data = retrieve_predictions_facts(conn)
                    text, cite_prov = text_of(layer, generate_predictions)
                    if text:
                        generated_texts[layer] = text
                        store_layer("PREDICTIONS", text, PREDICTIONS_LAYER_FILE,
                                    [f"Input: {data['count']} behavioral identity-tier facts"],
                                    citation_provenance=cite_prov)

            files = {"anchors": ANCHORS_LAYER_FILE, "core": CORE_LAYER_FILE,
                     "predictions": PREDICTIONS_LAYER_FILE}
            for layer in layers:
                if layer not in generated_texts and files[layer].exists():
                    print(f"\n  WARNING: {files[layer].name} is from an earlier run. This run did "
                          f"not replace it, and it is still served.")
            if not_written:
                print(f"\nERROR: {len(not_written)} of {len(layers)} layer(s) not written: "
                      + "; ".join(f"{k.upper()} ({v})" for k, v in not_written.items()))
                print("  Run it again with: "
                      + " && ".join(f"baselayer author --layer {k}" for k in not_written))
                sys.exit(1)
        return

    if args.show:
        layers_to_show = [args.show] if args.show != "all" else ["anchors", "core", "predictions"]
        all_layers = read_all_layers()

        for layer in layers_to_show:
            text = all_layers.get(layer)
            if text:
                tokens = len(text) // 4
                print(f"\n--- {layer.upper()} (~{tokens} tokens) ---")
                print(text)
                print(f"--- END {layer.upper()} ---\n")
            else:
                file_map = {"anchors": ANCHORS_LAYER_FILE, "core": CORE_LAYER_FILE,
                            "predictions": PREDICTIONS_LAYER_FILE}
                print(f"\n  {layer.upper()}: not found at {file_map[layer]}")

        if args.show == "all":
            total_tokens = sum(len(t) // 4 for t in all_layers.values() if t)
            print(f"  Total: ~{total_tokens} tokens across {sum(1 for t in all_layers.values() if t)} layers")
        return

    if args.brief:
        all_layers = read_all_layers()
        parts = []

        if all_layers["anchors"]:
            parts.append("<epistemic_anchors>")
            parts.append(all_layers["anchors"])
            parts.append("</epistemic_anchors>")
            parts.append("")

        if all_layers["core"]:
            parts.append("<individual_overview>")
            parts.append(all_layers["core"])
            parts.append("</individual_overview>")
            parts.append("")

        if all_layers["predictions"]:
            parts.append("<behavioral_predictions>")
            parts.append(all_layers["predictions"])
            parts.append("</behavioral_predictions>")

        brief = "\n".join(parts)
        tokens = len(brief) // 4
        print(f"\n--- THREE-LAYER SPECIFICATION (~{tokens} tokens) ---\n")
        print(brief)
        print(f"\n--- END ---")
        return

    if args.store:
        layer_name, file_path = args.store
        layer_name = layer_name.lower()
        if layer_name not in ("anchors", "core", "predictions"):
            print(f"ERROR: Invalid layer name '{layer_name}'. Use: anchors, core, predictions")
            return

        source = Path(file_path)
        if not source.exists():
            print(f"ERROR: File not found: {source}")
            return

        text = source.read_text(encoding="utf-8").strip()
        file_map = {
            "anchors": ANCHORS_LAYER_FILE,
            "core": CORE_LAYER_FILE,
            "predictions": PREDICTIONS_LAYER_FILE,
        }
        store_layer(layer_name.upper(), text, file_map[layer_name],
                     ["Manually authored, stored via --store"])
        return

    parser.print_help()


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    main()
