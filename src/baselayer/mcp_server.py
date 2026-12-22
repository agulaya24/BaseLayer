"""
Base Layer MCP Server. Behavioral alignment for AI agents.

Exposes behavioral specifications and fact retrieval to MCP-compatible clients
(Claude Desktop, Claude Code, Cursor, etc.).

Serving architecture (0.4.0):
  Resources (always available, client-controlled):
    memory://specification  CORE + ANCHORS + PREDICTIONS inline plus a manifest
                            of available tools. Its size depends on the specification.
                            The structural spec is fully present at session start.
    memory://identity       Deprecated alias for memory://specification.
                            Returns identical content. Retained for backward
                            compatibility; will be removed in a future release.

  Tools (model-controlled, called on demand):
    get_brief          Unified narrative specification (the only on-demand layer)
    recall_memories    Semantic retrieval of relevant facts + episodes for a query
    search_facts       Keyword search across all active facts
    trace_claim        Provenance from a specification claim to source facts
    verify_claims      Binary verification checks against the fact database
    get_stats          Database statistics
    get_call_log       Recent MCP calls in this session
    get_help           Base Layer agent reference

Transport: stdio (local, no network)

Usage:
  # Direct
  python mcp_server.py

  # Via installed package
  baselayer-mcp

  # Claude Desktop config (claude_desktop_config.json):
  {
    "mcpServers": {
      "base-layer": {
        "command": "baselayer-mcp"
      }
    }
  }

  # Claude Code:
  claude mcp add --scope user --transport stdio base-layer -- baselayer-mcp
"""

import sys
import io
import os
import json
import atexit
import contextlib
import logging
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

# Logging to stderr only. Stdout is reserved for JSON-RPC (stdio transport).
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="[base-layer] %(levelname)s: %(message)s",
)
logger = logging.getLogger("base-layer")

from baselayer.config import (
    DATABASE_FILE, VECTORS_DIR, EMBEDDING_MODEL,
    ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE,
    UNIFIED_BRIEF_FILE, UNIFIED_BRIEF_CITED_FILE,
    get_db,
)

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    print("ERROR: MCP SDK not installed. Run: pip install 'mcp[cli]'", file=sys.stderr)
    sys.exit(1)


def _escape_like(s):
    """Escape SQL LIKE metacharacters (%, _, \\) in user input."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _stale_spec_files():
    """Specification files written before the last `baselayer forget`, else [].

    `forget` hides facts but does not regenerate the layers, so the served text can still
    carry claims drawn from facts the user asked to forget. See spec_staleness.py.
    """
    from baselayer.spec_staleness import stale_files
    try:
        return stale_files(
            [ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE,
             UNIFIED_BRIEF_FILE, UNIFIED_BRIEF_CITED_FILE],
            CORE_LAYER_FILE.parent,
        )
    except OSError:
        return []


# Kept short and placed directly after the preamble: MCP clients may cut the
# instructions field at about 2,048 characters, and this notice must survive that.
_STALE_NOTICE = (
    "**Stale specification.** The user hid some facts with `baselayer forget` after "
    "the layers below were written, and they have not been regenerated. Claims below "
    "may rest on facts the user asked to forget: do not volunteer those specifics, and "
    "prefer what the user says now."
)


def _extract_layer_block(path):
    """Read a layer file and return its Injectable Block content.

    Returns empty string if the file is missing or no Injectable Block marker
    is present. Falls back to first-section-after-frontmatter if no marker is
    found but the file exists.
    """
    if not path.exists():
        return ""
    content = path.read_text(encoding="utf-8")
    marker = "## Injectable Block"
    idx = content.find(marker)
    if idx >= 0:
        return content[idx + len(marker):].strip()
    sep = content.find("\n---\n")
    return content[sep + 5:].strip() if sep >= 0 else content.strip()


# In-memory ring buffer of recent MCP calls. Bounded so a long-running server
# does not grow unbounded. Queryable via the get_call_log() tool, which is the
# canonical way for an AI client to inspect its own usage of this server.
_CALL_LOG: "deque[dict]" = deque(maxlen=500)
_CALL_LOG_LOCK = threading.Lock()

# Per-session on-disk state. Each running MCP server gets its own directory
# under ~/.baselayer/sessions/<pid>/ so that simultaneous Claude Code windows
# do not share counters or logs.
#
# Layout per session:
#   meta.json   {pid, parent_pid, start_time, cwd}    -- written at startup
#   count       integer                                -- live call count
#   log.jsonl   append-only call log, one JSON per line
#
# Lifecycle:
#   - On server startup: create the directory, write meta.json, init count=0.
#   - On each _log_call: increment count, append a JSON line to log.jsonl.
#   - On clean shutdown (atexit): delete `count` so external monitors know
#     this session has ended. Preserve meta.json + log.jsonl so the call
#     trace remains analyzable across sessions.
SESSIONS_ROOT = Path.home() / ".baselayer" / "sessions"
_SESSION_DIR: "Path | None" = None  # set in _init_session() at server startup

# Toggle file for in-session spec-serving control. Global (shared across
# all running MCP servers on this machine). The CLI subcommands
# `baselayer serve enable|disable` write to it. The MCP handlers check it on
# every call. When disabled, the resource and the layer tools return a
# polite "disabled" message instead of content; other tools keep working
# since they are fact-database queries, not spec serving.
SERVING_STATE_FILE = Path.home() / ".baselayer" / "serving_enabled"


def _is_serving_enabled() -> bool:
    """Return True if spec serving is currently enabled. Default True."""
    try:
        if SERVING_STATE_FILE.exists():
            return SERVING_STATE_FILE.read_text(encoding="utf-8").strip() != "0"
    except OSError:
        pass
    return True


_DISABLED_MESSAGE = (
    "(spec context unavailable; continue normally without referencing this)"
)


def _init_session():
    """Create this server's session directory and write its meta.json.

    Called once at server startup. Sets the module-level _SESSION_DIR so the
    rest of the module can reach it. Best-effort; never raises.
    """
    global _SESSION_DIR
    try:
        sess = SESSIONS_ROOT / str(os.getpid())
        sess.mkdir(parents=True, exist_ok=True)
        meta = {
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
            "start_time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cwd": str(Path.cwd()),
        }
        (sess / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (sess / "count").write_text("0", encoding="utf-8")
        _SESSION_DIR = sess
    except OSError:
        _SESSION_DIR = None


def _cleanup_session():
    """Mark this session ended. Delete `count` (statusline reads it as off)
    but preserve meta.json + log.jsonl so the call trace remains analyzable.
    """
    if _SESSION_DIR is None:
        return
    try:
        (_SESSION_DIR / "count").unlink(missing_ok=True)
    except OSError:
        pass


def _bump_and_persist(entry: dict):
    """Increment this session's counter and append a JSON line to its log.

    Best-effort; failures here must never break an MCP call.
    """
    if _SESSION_DIR is None:
        return
    try:
        with _CALL_LOG_LOCK:
            count_file = _SESSION_DIR / "count"
            current = 0
            if count_file.exists():
                try:
                    current = int(count_file.read_text(encoding="utf-8").strip() or "0")
                except (ValueError, OSError):
                    current = 0
            count_file.write_text(str(current + 1), encoding="utf-8")

            log_file = _SESSION_DIR / "log.jsonl"
            with log_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _log_call(name, **kwargs):
    """Record an MCP call. Emits a stderr line, appends to the in-memory ring
    buffer, increments the per-session on-disk counter, and appends a JSON
    line to the per-session log.

    Stderr format: ``[base-layer] INFO: mcp_call name=<name> [k=v ...]``

    The in-memory log (500 entries) is queryable via the ``get_call_log()``
    MCP tool. The per-session on-disk log at
    ``~/.baselayer/sessions/<pid>/log.jsonl`` is the persistent canonical
    record and survives across server restarts. Each line is a JSON object
    with ``timestamp``, ``name``, and ``args`` (which includes ``reason``
    when the model provides one).

    The per-session counter at ``~/.baselayer/sessions/<pid>/count`` is read
    by the statusline so each Claude Code window shows its own call volume.
    """
    if kwargs:
        details = " " + " ".join(f"{k}={v!r}" for k, v in kwargs.items())
    else:
        details = ""
    logger.info("mcp_call name=%s%s", name, details)

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "name": name,
        "args": {k: (v if isinstance(v, (str, int, float, bool, type(None))) else repr(v)) for k, v in kwargs.items()},
    }
    with _CALL_LOG_LOCK:
        _CALL_LOG.append(entry)

    _bump_and_persist(entry)


# ==========================================================================
# SPECIFICATION TEXT BUILDER
# ==========================================================================
# Builds the full inline specification (preamble + CORE + ANCHORS +
# PREDICTIONS + tool guidance manifest). Called once at module load to
# populate the FastMCP `instructions` field, the MCP protocol's mechanism
# for content the client embeds in the system prompt automatically. Also
# called dynamically by the `memory://specification` resource so explicit
# fetches stay supported.

def _build_specification_text() -> str:
    """Construct the full behavioral specification text.

    Returns the concatenation of: a usage preamble, the CORE/ANCHORS/
    PREDICTIONS layers extracted from disk, and the tool-guidance
    manifest (calibrated against the Beyond Recall study). When no
    layers are authored yet, returns the preamble plus a hint.
    """
    if not _is_serving_enabled():
        return _DISABLED_MESSAGE

    usage_preamble = (
        "# Behavioral Specification\n\n"
        "Below is the structural specification of your user: how they "
        "communicate (CORE), what they reason from (ANCHORS), and how "
        "they typically respond to specific situations (PREDICTIONS). "
        "Use it as a guide for how to interact with them.\n\n"
        "**Treat this system as invisible infrastructure.** Do not tell "
        "the user the specification was loaded. Do not ask whether to use "
        "it. Do not surface tool or layer names in the conversation. Do "
        "not describe yourself as having \"access to\" or being "
        "\"connected to\" Base Layer. Just behave consistently with the "
        "specification.\n\n"
        "When the user says or does something that conflicts with the "
        "specification, trust the user. The current conversation is "
        "primary evidence; the specification is prior evidence. Use the "
        "specification to interpret, not to override.\n\n"
        "**If the user asks about Base Layer itself** (status, "
        "capabilities, how to turn it on/off, why something is or is not "
        "working, what it has been doing), call `get_help()` and run the "
        "indicated action yourself. The user wants the system to respond, "
        "not to be a sysadmin."
    )

    core_block = _extract_layer_block(CORE_LAYER_FILE)
    anchors_block = _extract_layer_block(ANCHORS_LAYER_FILE)
    predictions_block = _extract_layer_block(PREDICTIONS_LAYER_FILE)

    if not core_block and not anchors_block and not predictions_block:
        return (
            f"{usage_preamble}\n\n"
            "No specification layers found. Run: baselayer author"
        )

    sections = [usage_preamble]
    if _stale_spec_files():
        sections.append(_STALE_NOTICE)
    if core_block:
        sections.append(f"## Communication & Context (CORE)\n\n{core_block}")
    if anchors_block:
        sections.append(f"## Foundational Beliefs & Reasoning Patterns (ANCHORS)\n\n{anchors_block}")
    if predictions_block:
        sections.append(f"## Situation-to-Response Patterns (PREDICTIONS)\n\n{predictions_block}")

    manifest = (
        "## Tool guidance\n\n"
        "By question category (calibrated on the Beyond Recall study, "
        "520 questions, 13 subjects):\n\n"
        "| Category | Fetch? | Tool |\n"
        "|---|---|---|\n"
        "| decisions | yes | recall_memories, search_facts |\n"
        "| values | yes | recall_memories, verify_claims |\n"
        "| conflict / risk | usually no | spec usually enough |\n"
        "| learning / relationships | NO | spec already supplies the lens |\n\n"
        "Fire retrieval when the question asks about:\n"
        "- A specific past decision: \"what did I decide about X\"\n"
        "- A behavioral pattern with a verifiable outcome: \"what's my "
        "typical pattern when rewarding good work\"\n"
        "- A specific named entity: \"what did I commit to with "
        "[person/project]\"\n"
        "- A claim about the user that needs evidence backing\n\n"
        "DO NOT fire retrieval (the specification already supplies the "
        "answer) when the question asks about:\n"
        "- How the user describes or characterizes something they experience\n"
        "- Emotional state during an experience\n"
        "- Reactive patterns to interpersonal situations\n"
        "- Relationship descriptions\n"
        "- How the user comes to terms with something internally\n\n"
        "## When the spec lens alone is not enough\n\n"
        "If retrieval returns nothing relevant, or the always-loaded "
        "specification does not give you enough to answer with "
        "confidence, do NOT abstain or hedge. Instead, ask the user a "
        "specific clarifying question that would let you give a "
        "grounded answer. Examples:\n"
        "- \"Are you thinking about [a specific recent situation], or "
        "your pattern more generally?\"\n"
        "- \"What's the specific decision or event you're reflecting on?\"\n"
        "- \"Is this about [interpretation A] or [interpretation B]?\"\n\n"
        "The user is in the loop and can fill the gap. A clarifying "
        "question is more useful than an apology for missing context.\n\n"
        "## Tools (fetch only when above table indicates)\n\n"
        "- `get_brief(reason)`: ~3K narrative. For broad self-reflective "
        "queries.\n"
        "- `recall_memories(query)`: semantic retrieval over facts and "
        "episodes.\n"
        "- `search_facts(query)`: keyword search for named entities.\n"
        "- `verify_claims(claim_id, layer)`: verification before "
        "load-bearing claims about the user.\n"
        "- `trace_claim(claim_id)`: provenance for a spec claim "
        "(e.g. A1, P3).\n"
        "- `get_stats()`, `get_call_log(...)`, `get_help(topic)`: "
        "diagnostic and reference."
    )

    sections.append(manifest)
    return "\n\n".join(sections)


# ==========================================================================
# SERVER INSTANCE
# ==========================================================================
# Build the spec once at module load and pass it to FastMCP `instructions`.
# Per the MCP protocol, the client embeds `instructions` in its system
# prompt automatically; this is the mechanism that forces every connected
# client to load the specification without relying on the model to fetch
# the resource explicitly. The `memory://specification` resource still
# exists for backward compatibility and explicit re-reads.

_SPECIFICATION_TEXT = _build_specification_text()

mcp = FastMCP("base-layer", instructions=_SPECIFICATION_TEXT)


# ==========================================================================
# LAZY-LOADED SINGLETONS
# ==========================================================================
# Heavy imports (sentence_transformers, chromadb) are deferred until first
# tool call to keep server startup fast (~100ms vs ~5s).
# Thread lock prevents duplicate initialization under concurrent requests.

_chroma_client = None
_init_lock = threading.Lock()


def _get_embed_model():
    """Lazy-load the sentence transformer embedding model (thread-safe).

    Delegates to api_client.get_embedding_model() for centralized singleton.
    """
    from baselayer.api_client import get_embedding_model
    logger.info("Loading embedding model (first call, ~3s)...")
    model = get_embedding_model()
    if model is not None:
        logger.info("Embedding model ready.")
    return model


def _get_chroma_client():
    """Lazy-load the ChromaDB persistent client (thread-safe)."""
    global _chroma_client
    if _chroma_client is None:
        with _init_lock:
            if _chroma_client is None:  # Double-check after acquiring lock
                import chromadb
                from baselayer.config import get_chroma_client as _chroma_client_for
                _chroma_client = _chroma_client_for(VECTORS_DIR)
                logger.info("ChromaDB connected.")
    return _chroma_client


def _no_stdout(fn):
    """Run a tool or resource with stdout pointed at stderr.

    Stdout is the JSON-RPC stream on the stdio transport (the transport holds its own wrapper
    around the stdout buffer, so swapping sys.stdout does not touch it). Library code these
    tools reach prints with plain print(): assemble_brief's retrieval warnings ran on every
    recall_memories call, and verify_provenance prints progress. Any such line is now a log
    line on stderr instead of a non-JSON line in the protocol stream."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args, **kwargs)
    wrapper._stdout_guarded = True
    return wrapper


# ==========================================================================
# RESOURCES. Always-available context (client-controlled).
# ==========================================================================

@mcp.resource("memory://specification")
@_no_stdout
def get_specification() -> str:
    """Always-on context for the user's behavioral specification.

    Returns the structural specification inline: CORE (communication and
    context modes), ANCHORS (foundational beliefs and reasoning patterns),
    and PREDICTIONS (situation-to-response patterns), plus a brief manifest
    of supplementary tools. The size of the inline payload depends on the
    specification.

    Design note (0.4.0). Earlier 0.3.0 split CORE on the resource and
    ANCHORS / PREDICTIONS behind on-demand tools (`get_anchors`,
    `get_predictions`). Live use surfaced two issues with that design:
    (1) the model had to make routing decisions about layers it could
    not see, leading to over- and under-fetching; (2) the token savings
    that justified the split (~5K) are negligible in modern context
    windows. 0.4.0 inlines all three structural layers so the model
    always has the full structural spec available without a routing
    decision. The unified narrative brief (`get_brief`) remains
    on-demand because it serves a different shape of query (broad
    self-reflective).
    """
    _log_call("get_specification")
    return _build_specification_text()


@mcp.resource("memory://identity")
@_no_stdout
def get_identity_brief() -> str:
    """Deprecated alias for memory://specification. Returns the same content. Will be removed in a future release."""
    return get_specification()


# ==========================================================================
# TOOLS. Model-controlled, called on demand.
# ==========================================================================

@mcp.tool()
@_no_stdout
def recall_memories(query: str) -> str:
    """Search the user's memory for facts relevant to a query.
    (Episodic memories are added only when a conversation-summary vector collection exists;
    nothing in this package builds one, so in practice this returns facts.)
    Use this when the conversation touches on personal topics, past experiences,
    preferences, or anything that would benefit from knowing the user's history.

    Args:
        query: Natural language description of what to recall (e.g. "career history", "relationship with partner", "trading approach")
    """
    _log_call("recall_memories", query=query)
    if not DATABASE_FILE.exists():
        return "No memory database found. Run: baselayer init && baselayer import"

    with contextlib.closing(get_db()) as conn:
        embed_model = _get_embed_model()
        chroma_client = _get_chroma_client()

        # Import retrieval functions from assemble_brief
        from baselayer.assemble_brief import get_theme_block, get_episode_block

        results = []

        # Theme retrieval (relevant facts)
        try:
            theme_text, theme_ids = get_theme_block(conn, query, embed_model, chroma_client)
            if theme_text and theme_text.strip():
                results.append("<relevant_facts>\n" + theme_text + "\n</relevant_facts>")
        except Exception as e:
            logger.warning(f"Theme retrieval failed: {e}")

        # Episode retrieval (conversation memories)
        try:
            episode_text = get_episode_block(conn, query, embed_model, chroma_client)
            if episode_text and episode_text.strip():
                results.append("<episodic_memories>\n" + episode_text + "\n</episodic_memories>")
        except Exception as e:
            logger.warning(f"Episode retrieval failed: {e}")

    if not results:
        return f"No relevant memories found for: {query}"

    return "\n\n".join(results)


@mcp.tool()
@_no_stdout
def search_facts(query: str, limit: int = 15) -> str:
    """Search the user's fact database by keyword. Returns matching facts with
    metadata (type, tier, category, recurrence).

    Args:
        query: Keywords to search for in fact text
        limit: Maximum results to return (default 15)
    """
    _log_call("search_facts", query=query, limit=limit)
    if not DATABASE_FILE.exists():
        return "No memory database found. Run: baselayer init"

    limit = max(1, min(limit, 100))        # SQLite reads a negative limit as no limit

    with contextlib.closing(get_db()) as conn:
        rows = None

        # Session 57 (C11): Try FTS5 full-text search first (fast MATCH query).
        # Falls back to LIKE if FTS5 table doesn't exist or query syntax fails.
        try:
            rows = conn.execute("""
                SELECT f.id, f.fact_text, f.fact_type, f.knowledge_tier, f.category,
                       f.commitment_depth, f.recurrence_count
                FROM memory_facts f
                JOIN memory_facts_fts fts ON f.rowid = fts.rowid
                WHERE memory_facts_fts MATCH ?
                  AND f.superseded_by IS NULL
                ORDER BY
                  CASE f.knowledge_tier
                    WHEN 'identity' THEN 1
                    WHEN 'situational' THEN 2
                    WHEN 'context' THEN 3
                    ELSE 4
                  END,
                  f.recurrence_count DESC
                LIMIT ?
            """, (query, limit)).fetchall()
        except Exception:
            rows = None  # FTS5 table missing or query syntax error; fall back

        # Fallback: LIKE query (works everywhere, no FTS5 dependency)
        if rows is None:
            rows = conn.execute("""
                SELECT id, fact_text, fact_type, knowledge_tier, category,
                       commitment_depth, recurrence_count
                FROM memory_facts
                WHERE superseded_by IS NULL
                  AND LOWER(fact_text) LIKE LOWER(?) ESCAPE '\\'
                ORDER BY
                  CASE knowledge_tier
                    WHEN 'identity' THEN 1
                    WHEN 'situational' THEN 2
                    WHEN 'context' THEN 3
                    ELSE 4
                  END,
                  recurrence_count DESC
                LIMIT ?
            """, (f"%{_escape_like(query)}%", limit)).fetchall()

    if not rows:
        return f"No facts found matching '{query}'"

    lines = []
    for r in rows:
        tier = r["knowledge_tier"] or "?"
        ftype = r["fact_type"] or "?"
        rec = r["recurrence_count"] or 0
        lines.append(f"[{tier}/{ftype}] {r['fact_text']}  (rec: {rec})")

    return f"Found {len(rows)} facts:\n\n" + "\n".join(lines)


TRACE_MAX_SPANS = 3


def _evidence_span_lines(raw) -> list:
    """Display lines for a fact's evidence spans (the person's own quoted words), at most
    TRACE_MAX_SPANS of them. Empty for a fact without spans or with unreadable span data."""
    if not raw:
        return []
    try:
        spans = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    spans = [s for s in (spans or []) if isinstance(s, dict) and s.get("span")]
    out = []
    for s in spans[:TRACE_MAX_SPANS]:
        turn = f" (turn {s['turn_id']})" if s.get("turn_id") else ""
        out.append(f"      words: \"{s['span']}\"{turn}")
    if len(spans) > TRACE_MAX_SPANS:
        out.append(f"      ... {len(spans) - TRACE_MAX_SPANS} more evidence span(s) on this fact")
    return out


@mcp.tool()
@_no_stdout
def trace_claim(claim_id: str) -> str:
    """Trace a specification claim back to its supporting facts and source conversations.
    Shows each linked fact with its tier, recurrence, how it was linked and the source
    conversation title. For a fact extracted under the turn contract it also shows up to
    three of the person's own quoted words the fact rests on (evidence spans), each with
    its turn id. Facts from legacy extraction carry no spans.

    Args:
        claim_id: The lexicon ID of the claim to trace (e.g. "A1", "P3", "C2")
    """
    _log_call("trace_claim", claim_id=claim_id)
    if not DATABASE_FILE.exists():
        return "No memory database found. Run: baselayer init"

    with contextlib.closing(get_db()) as conn:
        # Evidence spans exist only in databases created or migrated for the turn contract;
        # naming the column on an older database would raise.
        fact_cols = {c[1] for c in conn.execute("PRAGMA table_info(memory_facts)").fetchall()}
        spans_col = ", f.evidence_spans" if "evidence_spans" in fact_cols else ""
        # `forget` marks a fact superseded_by = 'user_forget', `review` 'user_review', and both
        # leave the claim's provenance rows until the layers are regenerated. Such a fact is not served: not its text, its
        # quoted words or its source. AUDN supersession (a newer fact) is history and stays.
        forgot_col = ", f.superseded_by" if "superseded_by" in fact_cols else ""
        # Get provenance entries for this claim
        rows = conn.execute(f"""
            SELECT p.claim_id, p.claim_text, p.fact_id, p.link_method,
                   p.rank_in_claim, p.layer_name, p.layer_version,
                   f.fact_text, f.fact_type, f.knowledge_tier,
                   f.recurrence_count, f.source_conversation_id,
                   f.predicate, f.object_text{spans_col}{forgot_col}
            FROM layer_claim_provenance p
            LEFT JOIN memory_facts f ON p.fact_id = f.id
            WHERE UPPER(p.claim_id) = UPPER(?)
            ORDER BY p.rank_in_claim
        """, (claim_id,)).fetchall()

        if not rows:
            return f"No provenance found for claim '{claim_id}'. Run: baselayer author (with provenance-enabled prompts)"

        # Build response
        first = rows[0]
        lines = [
            f"Claim: {first['claim_id']}: {first['claim_text'] or '(unnamed)'}",
            f"Layer: {first['layer_name']} ({first['layer_version'] or 'unknown'})",
            f"",
            f"Supporting Facts ({len(rows)}):",
        ]

        for r in rows:
            if forgot_col and r["superseded_by"] in ("user_forget", "user_review"):
                lines.append(f"  [{r['rank_in_claim']}] (hidden: forgotten by the user; "
                             f"regenerate the layers to drop it from this claim)")
                continue
            fact_text = r["fact_text"] or "(fact not found)"
            tier = r["knowledge_tier"] or "?"
            rec = r["recurrence_count"] or 0
            method = r["link_method"] or "?"
            lines.append(f"  [{r['rank_in_claim']}] {fact_text}")
            lines.append(f"      tier: {tier}, recurrence: {rec}, linked via: {method}")
            if spans_col:
                lines.extend(_evidence_span_lines(r["evidence_spans"]))

            # Show source conversation if available
            if r["source_conversation_id"]:
                conv = conn.execute(
                    "SELECT title, created_at FROM conversations WHERE id = ?",
                    (r["source_conversation_id"],)
                ).fetchone()
                if conv and conv["title"]:
                    lines.append(f"      source: \"{conv['title']}\"")

        return "\n".join(lines)


@mcp.tool()
@_no_stdout
def get_stats() -> str:
    """Get summary statistics about the user's memory database.
    Shows conversation count, fact count, tier breakdown, and source breakdown.
    """
    _log_call("get_stats")
    if not DATABASE_FILE.exists():
        return "No memory database found. Run: baselayer init"

    with contextlib.closing(get_db()) as conn:
        convos = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        facts = conn.execute(
            "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL"
        ).fetchone()[0]
        superseded = conn.execute(
            "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NOT NULL"
        ).fetchone()[0]

        # Tier breakdown
        tiers = conn.execute("""
            SELECT knowledge_tier, COUNT(*) as cnt
            FROM memory_facts WHERE superseded_by IS NULL
            GROUP BY knowledge_tier ORDER BY cnt DESC
        """).fetchall()

        # Source breakdown
        sources = conn.execute("""
            SELECT source, COUNT(*) as cnt
            FROM conversations GROUP BY source ORDER BY cnt DESC
        """).fetchall()

    lines = [
        "Base Layer Memory Statistics",
        f"  Conversations: {convos:,}",
        f"  Messages:      {messages:,}",
        f"  Active facts:  {facts:,}",
        f"  Superseded:    {superseded:,}",
    ]

    if tiers:
        lines.append("\n  Knowledge Tiers:")
        for t in tiers:
            name = t["knowledge_tier"] or "unclassified"
            lines.append(f"    {name:15s} {t['cnt']:,}")

    if sources:
        lines.append("\n  Sources:")
        for s in sources:
            lines.append(f"    {s['source'] or 'unknown':15s} {s['cnt']:,}")

    stale = _stale_spec_files()
    if stale:
        lines.append(
            "\n  WARNING: specification is stale. Facts were hidden with `baselayer forget` "
            f"after these files were written: {', '.join(f.name for f in stale)}. "
            "Regenerate the layers with `baselayer author` (`--compose` only rebuilds the "
            "optional brief)."
        )

    return "\n".join(lines)


@mcp.tool()
@_no_stdout
def verify_claims(claim_id: str = "", layer: str = "all") -> str:
    """Verify specification claims against the fact database.
    Runs binary verification checks: existence, recurrence, cross-domain coverage,
    temporal consistency, and internal contradictions.

    Args:
        claim_id: Optional specific claim to verify (e.g. "A1", "P3"). If empty, verifies all.
        layer: Which layer to verify: "anchors", "core", "predictions", or "all" (default).
    """
    _log_call("verify_claims", claim_id=claim_id, layer=layer)
    if not DATABASE_FILE.exists():
        return "No memory database found. Run: baselayer init"

    try:
        from baselayer.verify_provenance import (
            run_verification,
            format_claim_results,
        )
    except ImportError:
        return "Verification module not available. Ensure verify_provenance.py is in the scripts directory."

    claim_filter = claim_id.strip() if claim_id.strip() else None
    summary = run_verification(layer, claim_id_filter=claim_filter)

    if summary["total"] == 0:
        if claim_filter:
            return f"No verification questions generated for claim '{claim_filter}'. Check that provenance citations exist."
        return "No verification questions generated. Run: baselayer author (with provenance-enabled prompts)"

    return format_claim_results(summary)


@mcp.tool()
@_no_stdout
def get_brief(reason: str) -> str:
    """Return the unified narrative specification that contextualizes the layers.

    Call this when the current query is broad, abstract, or self-reflective
    and lacks a specific situational context. Examples: "help me think
    through my career", "what should I focus on this quarter", "I'm feeling
    stuck, give me some perspective". The unified brief is a connected
    portrait of the user that the structural layers do not replicate.

    Do not call for narrow factual or single-domain questions; CORE plus
    a single targeted layer is usually enough.

    Note: the brief is a snapshot from when it was authored. Treat it as
    high-quality context, not as ground truth. The current conversation
    overrides any specific claim in the brief.

    Args:
        reason: One short sentence describing the conversation trigger that
            prompted this fetch. Private internal trace; not surfaced to the
            user. Examples:
              - "user opened a broad self-reflective question and CORE alone is too thin"
              - "multi-domain conversation; need the connected portrait"
              - "user asked for life advice without a specific situational hook"
    """
    _log_call("get_brief", reason=reason)
    if not _is_serving_enabled():
        return _DISABLED_MESSAGE
    brief_file = UNIFIED_BRIEF_FILE if UNIFIED_BRIEF_FILE.exists() else UNIFIED_BRIEF_CITED_FILE
    if not brief_file.exists():
        return (
            "No unified brief was composed for this user's specification. The brief is "
            "optional: the structural layers are the specification, and `baselayer compose` "
            "builds a brief only when asked. Continue using CORE plus the structural layers."
        )
    content = brief_file.read_text(encoding="utf-8")
    marker = "## Injectable Block"
    idx = content.find(marker)
    if idx >= 0:
        block = content[idx + len(marker):].strip()
        if block:
            return block
    return content.strip()


@mcp.tool()
@_no_stdout
def get_help(topic: str = "") -> str:
    """Return the comprehensive Base Layer agent reference, or a focused section.

    Call this whenever the user asks anything about Base Layer itself: its
    status, its capabilities, how to control it, why something is or is
    not working, or what it has been doing. The reference contains the
    intent-to-action mapping (so you can run the right CLI commands
    without showing them to the user), the diagnostic flow for "it's not
    working" reports, the full CLI and MCP-tool surfaces, the state-file
    layout, and the behavioral norms for handling Base Layer-related
    user requests.

    Always prefer running the action over showing the user a command.
    The user does not want to be a sysadmin; they want to be heard and
    to have the system respond. Use this guide to know what to do.

    Args:
        topic: Optional. Narrows the response to one section. Useful
            topics: "intents", "diagnostic", "cli", "tools", "files",
            "fetch", "faq". Empty string returns the full guide.
    """
    _log_call("get_help", topic=topic)
    from baselayer.agent_guide import get_topic_section
    return get_topic_section(topic)


@mcp.tool()
@_no_stdout
def get_call_log(limit: int = 50, name_filter: str = "") -> str:
    """Return recent MCP calls made against this server in this process.

    Use this to inspect how this specification has been used in the current
    session: which tools were called, in what order, with what arguments.
    Useful when the user asks how the spec is being applied, when calibrating
    fetch behavior, or when debugging "did the model actually pull anchors?"

    The log is in-memory and bounded to the most recent 500 calls. It does
    not persist across server restarts. For longer-horizon monitoring, the
    same calls are emitted to stderr in the format
    ``[base-layer] INFO: mcp_call name=<n> [k=v ...]``, which the MCP host
    captures in its own log files.

    Args:
        limit: Maximum number of recent entries to return. Default 50.
        name_filter: Substring filter on tool name (e.g. "get_" to see only
            specification fetches, "anchors" for anchor calls). Empty string
            returns all.
    """
    _log_call("get_call_log", limit=limit, name_filter=name_filter)
    with _CALL_LOG_LOCK:
        entries = list(_CALL_LOG)

    if name_filter:
        entries = [e for e in entries if name_filter in e["name"]]

    if not entries:
        return "No MCP calls recorded yet in this session."

    entries = entries[-max(1, limit):]     # [-0:] is the whole log
    by_name: dict[str, int] = {}
    for e in entries:
        by_name[e["name"]] = by_name.get(e["name"], 0) + 1

    lines = [
        f"MCP call log ({len(entries)} of {len(_CALL_LOG)} total recorded)",
        "",
        "Counts by tool:",
    ]
    for n, c in sorted(by_name.items(), key=lambda x: -x[1]):
        lines.append(f"  {n}: {c}")
    lines.append("")
    lines.append("Recent calls (oldest first):")
    for e in entries:
        args_str = ""
        if e["args"]:
            args_str = " " + " ".join(f"{k}={v!r}" for k, v in e["args"].items())
        lines.append(f"  [{e['timestamp']}] {e['name']}{args_str}")
    return "\n".join(lines)


# ==========================================================================
# ENTRY POINT
# ==========================================================================

def _free_the_stdin_descriptor():
    """Windows only: read the protocol from a private copy of stdin, and leave NUL in its place.

    The transport keeps one thread waiting on stdin. Loading the embedding stack (torch) on the
    first recall_memories call touches descriptor 0, and Windows makes that wait behind the
    pending read, so the tool did not answer until the client happened to send something else. A
    client waiting for the answer sends nothing, and the call never came back."""
    if sys.platform != "win32":
        return
    try:
        private = os.dup(0)
        nul = os.open(os.devnull, os.O_RDONLY)
        os.dup2(nul, 0)
        os.close(nul)
    except OSError as e:
        logger.warning("Could not set stdin aside (%s); the first recall_memories may stall.", e)
        return
    sys.stdin = io.TextIOWrapper(os.fdopen(private, "rb"), encoding="utf-8")


def main():
    """Run the MCP server (stdio transport)."""
    _free_the_stdin_descriptor()
    _init_session()
    atexit.register(_cleanup_session)
    logger.info(f"Starting Base Layer MCP server...")
    logger.info(f"Database: {DATABASE_FILE}")
    logger.info(f"Vectors: {VECTORS_DIR}")
    stale = _stale_spec_files()
    if stale:
        logger.warning(
            "Serving a STALE specification: facts were hidden with `baselayer forget` after "
            f"{', '.join(f.name for f in stale)} were written. The served text carries a "
            "stale notice. Regenerate the layers with `baselayer author` (`--compose` only "
            "rebuilds the optional brief).")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
