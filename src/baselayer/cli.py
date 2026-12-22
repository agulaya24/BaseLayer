#!/usr/bin/env python3
"""
Base Layer CLI: Personal AI Memory System

Pipeline (4 steps): Import -> Extract -> Embed -> Author. Compose (a unified prose brief
from the authored layers) is optional and separate: `baselayer compose`.

The 4-step sequence above is the canonical logical order documented in
docs/core/ARCHITECTURE.md. The one-command runner `baselayer run` groups embed
into a post-authoring traceability phase together with tiering and verification
for efficiency; step-by-step usage (baselayer embed between extract and author)
runs the logical order directly. Both produce the same final artifacts.

Usage:
    baselayer run <file> [-y]               One-command pipeline: import > extract > author > traceability
    baselayer ui                            Local drag-and-drop web interface
    baselayer init                          Initialize a fresh database
    baselayer import <file> [--source X]    Import conversations (chatgpt/claude/journal)
    baselayer extract [--limit N]           Extract facts from conversations
    baselayer extract --identity-only       Extract identity traits from Claude Code sessions
    baselayer embed                         Generate vector embeddings (optional utility)
    baselayer author [--layer X]            Generate the three specification layers (requires Anthropic API key)
    baselayer compose                       OPTIONAL, legacy: compose a unified brief from the deployed layers (Opus API)
    baselayer brief <message>               Assemble a memory brief for a message
    baselayer chat                          Interactive chat with memory-augmented Claude
    baselayer checkpoint <stage>            Quality gate reports (extraction/all)
    baselayer batch-extract --submit        Submit batch re-extraction (Anthropic Batch API, 50% cost)
    baselayer batch-extract --status        Check batch processing status
    baselayer batch-extract --process       Process completed batch results
    baselayer stats                         Show database statistics
    baselayer search <query>                Search facts by keyword or semantics
    baselayer review                        Review and correct facts interactively
    baselayer forget --fact ID              Hide (soft-delete) a specific fact by ID
    baselayer forget --conversation ID      Hide (soft-delete) all facts from a conversation
    baselayer forget --all                  Hide (soft-delete) ALL facts (requires confirmation)
    baselayer estimate                      Estimate API cost for extraction
    baselayer rebuild-fts                    Rebuild FTS5 full-text search index
"""

import contextlib
import sys
import time
import io
import os
import argparse
from pathlib import Path

# Fix Windows encoding: prevent UnicodeEncodeError on cp1252 stdout
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")



def _consent_record(via):
    """Explicit record of the data-processing acknowledgement, written to
    entity_map.json. Extraction-side consumers skip underscore-prefixed keys."""
    from datetime import datetime, timezone
    return {
        "acknowledged": True,
        "via": via,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def cmd_init(args):
    """Initialize a fresh Base Layer database."""
    import json
    from baselayer.config import PROJECT_ROOT, DATABASE_FILE, database_initialized

    # Create directory structure
    dirs = [
        PROJECT_ROOT / "data" / "database",
        PROJECT_ROOT / "data" / "vectors",
        PROJECT_ROOT / "data" / "raw",
        PROJECT_ROOT / "data" / "identity_layers",
        PROJECT_ROOT / "data" / "imports",
    ]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)

    # database_initialized(), not DATABASE_FILE.exists(): sqlite3.connect() creates
    # the file before the first query, so a failed first `import` leaves a zero-table
    # memory.db behind. Refusing to init over that file strands the user (import
    # cannot run, init will not run, and nothing says --force). A database with no
    # tables holds no data, so re-initialising it is safe and is what the user meant.
    if DATABASE_FILE.exists() and not database_initialized():
        print(f"Found a database file with no tables at {DATABASE_FILE}")
        print("(this is what a failed import leaves behind). Initializing it.")
        print()
    if database_initialized() and not getattr(args, "force", False):
        print(f"Database already exists at {DATABASE_FILE}")
        # THE THIRD SURFACE FOR THIS CLAIM, AND THE SECOND TO BE WRONG. The argparse help
        # said --force deletes data; it was corrected. This print said the same thing and was
        # missed in that pass, so the CLI contradicted its own help text for one commit.
        # init_database.py has zero DROP and zero DELETE: --force re-runs CREATE TABLE IF NOT
        # EXISTS and removes nothing.
        print("Use --force to re-run initialization. It does NOT delete anything.")
        print("For a clean re-extraction: `python -m baselayer.extract_facts --reset`")
        print("(irreversible: deletes extracted facts, the extraction log and the fact vectors;")
        print("keeps conversations and user corrections). Safest: point MEMORY_SYSTEM_ROOT at")
        print("an empty directory. `forget --all` plus deleting data/vectors/ is NOT a reset:")
        print("the extraction log still marks every conversation as done.")
        return

    # --- Privacy disclosure ---
    print()
    print("  Privacy Notice:")
    print("    Base Layer stores all data locally on your machine.")
    print("    During fact extraction, conversation text is sent to the Anthropic API")
    print("    (Claude Haiku) for processing, and later stages send facts and excerpts.")
    print("    Anthropic keeps API inputs and outputs for a limited time under its own")
    print("    policy (30 days by default when this was written, 2026-12-22; zero retention")
    print("    needs a separate agreement). See https://www.anthropic.com/legal/privacy.")
    print()
    print("    By continuing, you acknowledge this data processing.")
    if getattr(args, "accept_data_processing", False):
        # Non-interactive path. The flag is the acknowledgement: it names the
        # disclosure it accepts, and it is recorded in entity_map.json below.
        # A generic --yes would silently default a privacy disclosure; this does not.
        consent_via = "--accept-data-processing flag"
        print("    Acknowledged via --accept-data-processing.")
    else:
        try:
            consent = input("    Continue? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            # No terminal to answer the prompt (CI, piped stdin). Exit non-zero:
            # a cancelled setup that exits 0 reads as success, and every later
            # stage then fails against the empty database for unrelated-looking
            # reasons.
            print()
            print("  Setup cancelled: no interactive input available to acknowledge")
            print("  the privacy notice. For non-interactive use, run:")
            print("    baselayer init --accept-data-processing [--name NAME] [--pronouns PRONOUNS]")
            sys.exit(1)
        if consent in ("n", "no"):
            print("  Setup cancelled.")
            sys.exit(1)
        consent_via = "interactive prompt"
    print()

    # A re-run (--force) keeps the name and pronouns already saved unless it is given new ones.
    # They decide whose facts the extracted ones are, and the prompts below return nothing when
    # there is no terminal, so writing the answers back unconditionally erased them.
    entity_map_path = PROJECT_ROOT / "data" / "entity_map.json"
    saved = {}
    if entity_map_path.exists():
        with open(entity_map_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
    saved_names, saved_pronouns = saved.get("_user_names") or [], saved.get("_user_pronouns")

    # --- User name prompt ---
    if getattr(args, "name", None):
        name_input = args.name.strip()
    else:
        try:
            name_input = input("  What name should the system use for you? ").strip()
        except (EOFError, KeyboardInterrupt):
            name_input = ""
    user_names = [name_input] if name_input else []
    if saved_names and name_input in ("", *saved_names):
        user_names = saved_names
        print(f"  Keeping the {len(saved_names)} saved name(s).")

    # --- Pronoun prompt ---
    print()
    if getattr(args, "pronouns", None):
        user_pronouns = args.pronouns.strip()
    else:
        print("  Pronouns for the specification layers (used in third-person descriptions):")
        print("    1. he/him")
        print("    2. she/her")
        print("    3. they/them")
        print("    4. Custom")
        try:
            pronoun_choice = input("  Select [1-4] (default: 3): ").strip()
        except (EOFError, KeyboardInterrupt):
            pronoun_choice = ""

        pronoun_map = {"1": "he/him", "2": "she/her", "3": "they/them"}
        if pronoun_choice in pronoun_map:
            user_pronouns = pronoun_map[pronoun_choice]
        elif pronoun_choice == "4":
            try:
                user_pronouns = input("  Enter custom pronouns: ").strip()
            except (EOFError, KeyboardInterrupt):
                user_pronouns = ""
            if not user_pronouns:
                user_pronouns = saved_pronouns or "they/them"
        elif saved_pronouns and not pronoun_choice:
            user_pronouns = saved_pronouns
            print(f"  Keeping the saved pronouns ({saved_pronouns}).")
        else:
            user_pronouns = "they/them"
    print()

    # --- Write entity_map.json ---
    entity_map = dict(saved, _user_names=user_names, _user_pronouns=user_pronouns,
                      _data_processing_consent=_consent_record(consent_via))
    tmp = entity_map_path.with_name(entity_map_path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entity_map, f, indent=4)
    os.replace(tmp, entity_map_path)
    print(f"  Saved identity config to {entity_map_path}")

    import baselayer.init_database as init_database
    init_database.main()
    print(f"\nBase Layer initialized at {PROJECT_ROOT}")
    print(f"Database: {DATABASE_FILE}")
    print(f"\nNext steps:")
    print(f"  Option A: Import existing conversations")
    print(f"    baselayer import <your-chatgpt-export.zip>")
    print(f"  Option B: Start from scratch with journal prompts")
    print(f"    baselayer journal")
    print(f"\n  Journal entries produce the highest-quality identity data.")
    print(f"  You can do both: import conversations AND journal.")


def cmd_import(args):
    """Import conversation history or text files."""
    import baselayer.import_conversations as import_conversations

    file_path = args.file
    if not Path(file_path).exists():
        print(f"Error: File not found: {file_path}")
        sys.exit(1)

    source = args.source
    if not source:
        # Auto-detect source from file extension and name
        p = Path(file_path)
        name = p.name.lower()
        exported = (import_conversations.detect_export(file_path)
                    if p.suffix.lower() in (".zip", ".json") else None)
        if p.is_dir() or p.suffix.lower() in (".txt", ".md", ".docx"):
            source = "text"
        elif exported:
            source = exported          # the content says so, whatever the file is called
        elif "chatgpt" in name or name.endswith(".zip"):
            source = "chatgpt"
        elif "claude" in name:
            source = "claude_web"
        elif "journal" in name:
            source = "journal"
        elif p.suffix.lower() == ".json":
            source = "json"
        else:
            source = "chatgpt"  # Default
        print(f"Auto-detected source: {source}")

    if source == "text":
        sys.argv = ["import_conversations.py", "--text", file_path]
    elif source == "json":
        sys.argv = ["import_conversations.py", "--json", file_path]
    else:
        sys.argv = ["import_conversations.py", f"--{source.replace('_', '-')}", file_path]
    import_conversations.main()


def _estimate_rate(model):
    """(input, output) USD per MTok for `model`, or None when no in-repo table has it.
    A dated id (claude-haiku-4-5-20251001) is looked up by its undated name."""
    found = _estimate_rate_source(model)
    return found[:2] if found else None


def _estimate_rate_source(model):
    """(input, output, as_of, source) for `model`, from the first table that has it: the
    extraction spend table (config.SPEND_RATES_BY_MODEL), then the dated distillation table
    in distillation/spend.py."""
    import re as _re
    from baselayer.config import SPEND_RATES_AS_OF, SPEND_RATES_SOURCE, spend_rates_for
    from baselayer.distillation.spend import RATES_AS_OF, RATES_PER_MTOK, RATES_SOURCE
    r = spend_rates_for(model)
    if r is not None:
        return r["input"], r["output"], SPEND_RATES_AS_OF, SPEND_RATES_SOURCE
    rate = RATES_PER_MTOK.get(model) or RATES_PER_MTOK.get(_re.sub(r"-\d{8}$", "", model or ""))
    return (rate[0], rate[1], RATES_AS_OF, RATES_SOURCE) if rate else None


def cmd_estimate(args):
    """Estimate the API cost of extracting what is imported and not yet extracted.

    Prices extraction only, from the extraction spend table in config.py (or, for a model it
    lacks, the dated rate table in distillation/spend.py). It is a floor, not a budget: the
    token count is approximate and authoring is not priced here."""
    # Sequential legacy extraction, the `baselayer run` default, so the legacy path's model.
    from baselayer.config import DATABASE_FILE, LEGACY_EXTRACTION_API_MODEL as EXTRACTION_API_MODEL, get_db
    from baselayer.distillation.spend import CHARS_PER_TOKEN, RATES_AS_OF, RATES_SOURCE

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:
        # Count conversations awaiting extraction
        total_convos = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        extracted = conn.execute("SELECT COUNT(DISTINCT conversation_id) FROM extraction_log").fetchone()[0]
        pending = total_convos - extracted

        # Estimate tokens from message content
        total_chars = conn.execute("""
            SELECT COALESCE(SUM(LENGTH(content_text)), 0)
            FROM messages m
            JOIN conversations c ON m.conversation_id = c.id
            WHERE c.id NOT IN (SELECT conversation_id FROM extraction_log)
        """).fetchone()[0]

    # Same characters-per-token assumption as the billed distillation estimates.
    input_tokens = int(total_chars / CHARS_PER_TOKEN)
    # Output assumption: about 200 tokens of JSON facts per conversation.
    output_tokens = pending * 200

    print(f"\n  Extraction Cost Estimate (a floor, not a budget)")
    print(f"  {'='*45}")
    print(f"  Total conversations:    {total_convos:,}")
    print(f"  Already extracted:      {extracted:,}")
    print(f"  Pending extraction:     {pending:,}")
    print(f"  Estimated input tokens: {input_tokens:,}")
    print(f"  Estimated output tokens:{output_tokens:,}")

    rate = _estimate_rate_source(EXTRACTION_API_MODEL)
    print(f"\n  Extraction model:       {EXTRACTION_API_MODEL}")
    if rate is None:
        print(f"  No rate for this model in the in-repo tables (distillation table dated "
              f"{RATES_AS_OF}); no cost is printed.")
    else:
        cost = (input_tokens / 1_000_000) * rate[0] + (output_tokens / 1_000_000) * rate[1]
        print(f"  Rate:                   ${rate[0]:g} in / ${rate[1]:g} out per million tokens,")
        print(f"                          in-repo table dated {rate[2]} ({rate[3]}).")
        print(f"                          Check current prices.")
        print(f"  Estimated extraction:   ${cost:,.2f}")

    print(f"\n  Covers sequential extraction only. batch-extract bills about half the per-token")
    print(f"  rate. Turn-contract extraction also sends preceding turns with each chunk as")
    print(f"  context, so it sends more input than counted here.")
    print(f"  Authoring is not priced here: distill and author-from-package print their own")
    print(f"  estimate before any call; static author (and run) and compose print none.")
    print()


def cmd_extract(args):
    """Extract facts from imported conversations."""
    from baselayer import config

    # Privacy reminder for API extraction
    print("  Note: Extraction sends conversation text to the Anthropic API for processing.")

    # Override backend if specified
    if args.backend:
        config.EXTRACTION_BACKEND = args.backend

    if config.EXTRACTION_BACKEND == "anthropic":
        _check_api_key()
        from baselayer.extract_facts import path_extraction_model, _turn_contract_enabled
        model = path_extraction_model(bool(getattr(args, "turn_contract", False))
                                      or _turn_contract_enabled())
        print(f"Using Anthropic API ({model}) for extraction")
    else:
        print(f"Using local Ollama ({config.LLM_MODEL}) for extraction")

    if args.identity_only:
        print("Mode: IDENTITY-ONLY: extracting personal traits from project conversations")

    import baselayer.extract_facts as extract_facts

    argv = ["extract_facts.py"]
    if args.limit:
        argv.extend(["--limit", str(args.limit)])
    if args.identity_only:
        argv.append("--identity-only")
    if args.source:
        # THE TWO --source VOCABULARIES ARE NOT THE SAME. `import --source` names an INPUT
        # FORMAT (text, chatgpt, claude_web, claude_code, journal); `extract --source` filters
        # on the value stored in conversations.source, which for text files is 'text_file'
        # (import_conversations.py:912). Forwarding the user's literal value made
        # `run <file> --source text` match zero conversations, so extraction reported
        # "No conversations to process" and the authoring gate aborted the run. The same file
        # through bare `extract` yields facts. Found by running it, not by reading it.
        argv.extend(["--source", _IMPORT_TO_STORED_SOURCE.get(args.source, args.source)])
    if getattr(args, 'document_mode', False):
        argv.append("--document-mode")
    if getattr(args, 'turn_contract', False):
        argv.append("--turn-contract")
    if getattr(args, 'retry_errors', False):
        argv.append("--retry-errors")
    sys.argv = argv
    extract_facts.main()


def cmd_embed(args):
    """Embed every imported message into the ChromaDB `messages` collection.

    `baselayer search` reads that collection. Fact vectors (`memory_facts`) are written
    during extraction, not here.
    """
    import baselayer.embed as embed
    sys.argv = ["embed.py"]
    embed.main()



def cmd_author(args):
    """Generate the three specification layers (ANCHORS, CORE, PREDICTIONS)."""
    _check_api_key()
    _check_extraction_complete()
    _check_fact_floor()

    import baselayer.author_layers as author_layers

    argv = ["author_layers.py", "--generate"]
    if args.layer:
        argv.append(args.layer)
    else:
        argv.append("all")
    if getattr(args, 'no_citations', False):
        argv.append("--no-citations")
    sys.argv = argv
    author_layers.main()

    # Check if any layers were actually generated
    from baselayer.config import ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE
    layers_exist = any(f.exists() for f in [ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE])
    if not layers_exist:
        print("\nNo layers were generated. Your dataset may not have enough identity-tier facts yet.")
        print("Run: baselayer stats")
        return

    # Chain compose step if requested
    if getattr(args, 'compose', False):
        print(f"\n{'='*60}")
        print(f"  Chaining unified brief composition...")
        cmd_compose(args)


def cmd_compose(args):
    """OPTIONAL, legacy: compose a unified narrative brief from the deployed layers.

    Not part of `baselayer run` or `author-from-package` by default. The three layers are the
    specification; the brief restates them as prose."""
    _check_api_key()
    _check_extraction_complete()
    _check_fact_floor()
    from baselayer.agent_pipeline import compose_unified_brief
    brief = compose_unified_brief()
    if brief:
        print(f"\n  Unified brief composed successfully.")
        print(f"  Length: {len(brief)} chars, ~{len(brief) // 4} tokens")
    else:
        print(f"\n  Composition failed. Check that layers are deployed.")
        sys.exit(1)


def _rate_argv(args):
    """Forward the distillation rate confirmation and spend confirmation (spend.py) to the
    module's own argv."""
    out = []
    if getattr(args, "rates_confirmed", None):
        out += ["--rates-confirmed", args.rates_confirmed]
    if getattr(args, "rate_in", None) is not None:
        out += ["--rate-in", str(args.rate_in)]
    if getattr(args, "rate_out", None) is not None:
        out += ["--rate-out", str(args.rate_out)]
    if getattr(args, "confirm_spend", None) is not None:
        out += ["--confirm-spend", str(args.confirm_spend)]
    return out


def cmd_distill(args):
    """EXPERIMENTAL: distill every fact into an auditable tree (interpretive distillation)."""
    _check_api_key()
    from baselayer.distillation import distill
    db = args.db
    if not db:
        from baselayer.config import DATABASE_FILE
        db = str(DATABASE_FILE)
    argv = ["distill.py", "--db", db, "--out", args.out,
            "--model", args.model, "--max-facts", str(args.max_facts),
            "--limit-chunks", str(args.limit_chunks), "--partition", args.partition,
            "--seed", str(args.seed)]
    if args.layer is not None:
        # Forwarded only when given, so the module can warn when the control default applies.
        argv += ["--layer", args.layer]
    if args.checkpoint:
        argv += ["--checkpoint", args.checkpoint]
    if args.resume_from:
        argv += ["--resume-from", args.resume_from]
    if args.write_provenance:
        argv.append("--write-provenance")
    if getattr(args, "include_other_subjects", False):
        argv.append("--include-other-subjects")
    if getattr(args, "exclude_ids", None):
        argv += ["--exclude-ids", args.exclude_ids]
    argv += _rate_argv(args)
    sys.argv = argv
    distill.main()


def cmd_assemble(args):
    """EXPERIMENTAL: stratify one or more distillation trees into a handoff package."""
    from baselayer.distillation import assemble
    argv = ["assemble.py"] + list(args.trees) + ["--out", args.out]
    if args.min_runs is not None:
        argv += ["--min-runs", str(args.min_runs)]
    if getattr(args, "shard_token_budget", None) is not None:
        argv += ["--shard-token-budget", str(args.shard_token_budget)]
    sys.argv = argv
    assemble.main()


def cmd_verify_spec(args):
    """Post-specification verification: read-only on the corpus, writes only --out."""
    from baselayer.verification import run as verify_run
    sys.exit(verify_run.execute(args))


def cmd_consolidate(args):
    """Consolidation: always-on claims plus a trigger index from an authored spec. No model
    call; reads the spec dir, writes only --out."""
    from baselayer.consolidation import run as consolidate_run
    sys.exit(consolidate_run.execute(args))


def cmd_author_from_package(args):
    """EXPERIMENTAL: author layers from handoff packages (citations required by schema); the
    unified brief only with --compose."""
    _check_api_key()
    from baselayer.distillation import author_from_package
    argv = ["author_from_package.py", "--outdir", args.outdir, "--model", args.model,
            "--effort", args.effort]
    if getattr(args, "compose", False):
        argv.append("--compose")
    if args.max_tokens is not None:
        argv += ["--max-tokens", str(args.max_tokens)]
    if getattr(args, "db", None):
        argv += ["--db", args.db]
    for pkg in args.package:
        argv += ["--package", pkg]
    argv += _rate_argv(args)
    sys.argv = argv
    author_from_package.main()


def cmd_brief(args):
    """Assemble a memory brief for a message."""
    import baselayer.assemble_brief as assemble_brief
    sys.argv = ["assemble_brief.py", "--show-brief", args.message]
    assemble_brief.main()


def cmd_chat(args):
    """Interactive chat with memory-augmented Claude."""
    _check_api_key()
    import baselayer.assemble_brief as assemble_brief
    sys.argv = ["assemble_brief.py", "--interactive"]
    assemble_brief.main()


def cmd_checkpoint(args):
    """Run pipeline quality checkpoint reports."""
    from baselayer.checkpoint import run_checkpoint
    run_checkpoint(args.stage)



def cmd_log(args):
    """Inspect MCP call logs for per-session call traces.

    Each running MCP server keeps its own session directory under
    ~/.baselayer/sessions/<pid>/ with meta.json + count + log.jsonl.
    Sessions persist on disk after the server exits (count is removed
    on clean shutdown but log stays for analysis).
    """
    import json as _json
    from datetime import datetime
    from pathlib import Path

    sessions_root = Path.home() / ".baselayer" / "sessions"
    if not sessions_root.exists():
        print("No MCP sessions found. Has the server ever run?")
        return

    def _load_session(sess_dir):
        meta_file = sess_dir / "meta.json"
        if not meta_file.exists():
            return None
        try:
            meta = _json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, _json.JSONDecodeError):
            return None
        meta["dir"] = sess_dir
        meta["active"] = (sess_dir / "count").exists()
        meta["count"] = 0
        if meta["active"]:
            try:
                meta["count"] = int((sess_dir / "count").read_text(encoding="utf-8").strip() or "0")
            except (ValueError, OSError):
                meta["count"] = 0
        log_file = sess_dir / "log.jsonl"
        meta["log_lines"] = sum(1 for _ in log_file.open(encoding="utf-8")) if log_file.exists() else 0
        return meta

    sessions = []
    for d in sorted(sessions_root.iterdir()):
        if not d.is_dir():
            continue
        s = _load_session(d)
        if s is not None:
            sessions.append(s)

    if not sessions:
        print("No MCP sessions found.")
        return

    if args.action == "list":
        print(f"{'PID':>8} {'PARENT':>8} {'STATE':<8} {'COUNT':>6} {'LOGGED':>6}  STARTED                    CWD")
        for s in sessions:
            state = "active" if s["active"] else "ended"
            print(f"{s['pid']:>8} {s.get('parent_pid', '-'):>8} {state:<8} "
                  f"{s['count']:>6} {s['log_lines']:>6}  {s.get('start_time', '?'):<26} {s.get('cwd', '?')}")
        return

    if args.action == "stats":
        active = sum(1 for s in sessions if s["active"])
        total_calls = sum(s["log_lines"] for s in sessions)
        by_tool = {}
        for s in sessions:
            log_file = s["dir"] / "log.jsonl"
            if not log_file.exists():
                continue
            for line in log_file.open(encoding="utf-8"):
                try:
                    e = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                by_tool[e["name"]] = by_tool.get(e["name"], 0) + 1
        print(f"Sessions: {len(sessions)} ({active} active)")
        print(f"Total calls logged: {total_calls}")
        print("Calls by tool:")
        for n, c in sorted(by_tool.items(), key=lambda x: -x[1]):
            print(f"  {n:30s} {c:>6}")
        return

    # show / tail need a session
    pid = args.pid
    if pid is None:
        # default to most recent active, else most recent
        active_sessions = [s for s in sessions if s["active"]]
        target = active_sessions[-1] if active_sessions else sessions[-1]
        pid = target["pid"]
        print(f"(no --pid given; using {pid})\n")

    target = next((s for s in sessions if s["pid"] == pid), None)
    if target is None:
        print(f"No session with PID {pid}. Run `baselayer log list` to see available sessions.")
        return

    log_file = target["dir"] / "log.jsonl"
    if not log_file.exists():
        print(f"No log file for session {pid}.")
        return

    entries = []
    with log_file.open(encoding="utf-8") as f:
        for line in f:
            try:
                entries.append(_json.loads(line))
            except _json.JSONDecodeError:
                continue

    if args.action == "tail":
        entries = entries[-args.limit:]

    for e in entries:
        ts = e.get("timestamp", "?")
        name = e.get("name", "?")
        args_d = e.get("args") or {}
        reason = args_d.get("reason") or ""
        rest = {k: v for k, v in args_d.items() if k != "reason"}
        rest_str = ""
        if rest:
            rest_str = " " + " ".join(f"{k}={v!r}" for k, v in rest.items())
        if reason:
            print(f"[{ts}] {name}{rest_str}\n    reason: {reason}")
        else:
            print(f"[{ts}] {name}{rest_str}")


def cmd_serve(args):
    """Toggle MCP spec serving without restarting Claude Code.

    Writes a single character ('0' or '1') to ~/.baselayer/serving_enabled.
    The MCP server reads this file on every resource read and tool call.
    When disabled, the always-on resource and the layer tools (get_anchors,
    get_predictions, get_brief) return a polite "disabled" message instead
    of content. Other tools (recall_memories, search_facts, trace_claim,
    verify_claims, get_stats) continue to work since they are fact-database
    queries, not spec serving.

    The MCP server does NOT need to restart for this to take effect; the
    next call sees the new state.
    """
    from pathlib import Path

    state_file = Path.home() / ".baselayer" / "serving_enabled"

    if args.action == "enable":
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("1", encoding="utf-8")
        print("Spec serving: enabled")
    elif args.action == "disable":
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("0", encoding="utf-8")
        print("Spec serving: disabled")
    elif args.action == "status":
        if state_file.exists():
            try:
                value = state_file.read_text(encoding="utf-8").strip()
                state = "enabled" if value != "0" else "disabled"
            except OSError:
                state = "enabled (default; state file unreadable)"
        else:
            state = "enabled (default; no state file)"
        print(f"Spec serving: {state}")



def cmd_stats(args):
    """Show database statistics."""
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:
        convos = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        facts = conn.execute("SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL").fetchone()[0]
        superseded = conn.execute("SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NOT NULL").fetchone()[0]

        # Tier breakdown
        tiers = conn.execute("""
            SELECT knowledge_tier, COUNT(*) as cnt
            FROM memory_facts WHERE superseded_by IS NULL
            GROUP BY knowledge_tier ORDER BY cnt DESC
        """).fetchall()

        # Sources
        sources = conn.execute("""
            SELECT source, COUNT(*) as cnt
            FROM conversations GROUP BY source ORDER BY cnt DESC
        """).fetchall()

        print(f"\n  Base Layer Database Statistics")
        print(f"  {'='*40}")
        print(f"  Conversations:  {convos:,}")
        print(f"  Messages:       {messages:,}")
        print(f"  Active facts:   {facts:,}")
        print(f"  Superseded:     {superseded:,}")

        if tiers:
            print(f"\n  Knowledge Tiers:")
            for t in tiers:
                tier_name = t["knowledge_tier"] or "unclassified"
                print(f"    {tier_name:15s} {t['cnt']:,}")

        if sources:
            print(f"\n  Sources:")
            for s in sources:
                print(f"    {s['source'] or 'unknown':15s} {s['cnt']:,}")

        print()

    _print_stale_spec_warning()


def cmd_search(args):
    """Search facts by keyword or semantic similarity."""
    import baselayer.semantic_search as semantic_search
    from baselayer.config import MESSAGES_COLLECTION_NAME, VECTORS_DIR, get_chroma_client
    names = {getattr(c, "name", c) for c in get_chroma_client(VECTORS_DIR).list_collections()}
    if MESSAGES_COLLECTION_NAME not in names:
        print("Nothing to search yet: the imported messages have not been embedded. Run:")
        print("  baselayer embed      (local model, no API cost)")
        sys.exit(1)
    sys.argv = ["semantic_search.py", args.query]
    semantic_search.main()


def _delete_vectors(fact_ids):
    """Delete fact vectors from ChromaDB. Returns count of vectors removed."""
    from baselayer.config import VECTORS_DIR

    if not fact_ids:
        return 0

    try:
        import chromadb
    except ImportError:
        print("  WARNING: chromadb not available. Skipping vector cleanup.")
        return 0

    try:
        from baselayer.config import get_chroma_client as _chroma_client_for
        client = _chroma_client_for(VECTORS_DIR)
        collection = client.get_collection("memory_facts")
    except Exception as e:
        # Collection doesn't exist; nothing to delete
        print(f"WARNING: Could not access memory_facts collection: {e}", file=sys.stderr)
        return 0

    # ChromaDB delete only works with IDs that exist; filter first
    existing = set()
    for fid in fact_ids:
        try:
            result = collection.get(ids=[fid])
            if result and result["ids"]:
                existing.add(fid)
        except Exception:
            pass

    if existing:
        collection.delete(ids=list(existing))

    return len(existing)


def cmd_forget(args):
    """Soft-delete facts by ID, conversation, or all. Removes corresponding vectors."""
    import time
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    # Determine mode
    if args.all:
        mode = "all"
    elif args.fact:
        mode = "fact"
    elif args.conversation:
        mode = "conversation"
    else:
        print("Specify one of: --fact ID, --conversation ID, or --all")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:

        if mode == "fact":
            # Single fact by ID
            row = conn.execute(
                "SELECT id, fact_text FROM memory_facts WHERE id = ? AND superseded_by IS NULL",
                (args.fact,)
            ).fetchone()
            if not row:
                print(f"No active fact found with ID: {args.fact}. Nothing was hidden.")
                sys.exit(1)
            fact_ids = [row["id"]]
            print(f"\n  Fact: {row['fact_text'][:120]}")
            print(f"  ID:   {row['id']}")

        elif mode == "conversation":
            rows = conn.execute(
                "SELECT id, fact_text FROM memory_facts"
                " WHERE source_conversation_id = ? AND superseded_by IS NULL",
                (args.conversation,)
            ).fetchall()
            if not rows:
                print(f"No active facts found for conversation: {args.conversation}. "
                      f"Nothing was hidden.")
                sys.exit(1)
            fact_ids = [r["id"] for r in rows]
            print(f"\n  Found {len(rows)} active facts from conversation {args.conversation}")

        elif mode == "all":
            rows = conn.execute(
                "SELECT id FROM memory_facts WHERE superseded_by IS NULL"
            ).fetchall()
            if not rows:
                print("No active facts to delete.")
                return
            fact_ids = [r["id"] for r in rows]
            print(f"\n  This will soft-delete ALL {len(rows)} active facts.")
            try:
                confirm = input("  Type DELETE to confirm: ").strip()
            except (EOFError, KeyboardInterrupt):
                confirm = ""
            if confirm != "DELETE":
                print("  Cancelled.")
                return

        # Soft-delete in SQLite
        now = time.time()
        hidden = 0
        with conn:
            for fid in fact_ids:
                cur = conn.execute(
                    "UPDATE memory_facts SET superseded_by = 'user_forget', updated_at = ?"
                    " WHERE id = ? AND superseded_by IS NULL",
                    (now, fid),
                )
                hidden += cur.rowcount

        # Delete vectors from ChromaDB
        vectors_removed = _delete_vectors(fact_ids)

        print(f"\n  Hid {hidden} fact(s) (soft-delete).")
        print(f"  Removed {vectors_removed} vector(s) from ChromaDB.")
        print(f"  Facts are hidden, not permanently deleted. The fact rows can be recovered")
        print(f"  by clearing the superseded_by field; the removed vectors are not restored.")
        print(f"  Raw conversation text is NOT removed: the messages these facts were")
        print(f"  extracted from remain in the database.")

    if hidden:
        _mark_spec_stale_after_forget(hidden, mode)


def _mark_spec_stale_after_forget(hidden, mode):
    """Record the forget and tell the user which specification files it leaves stale."""
    from baselayer.config import IDENTITY_LAYERS_DIR
    from baselayer.spec_staleness import record_forget, stale_files, default_spec_files

    record_forget(IDENTITY_LAYERS_DIR, hidden, mode, files=default_spec_files())
    stale = stale_files(default_spec_files(), IDENTITY_LAYERS_DIR)
    if stale:
        print(f"\n  WARNING: your specification is now stale. It was authored before this")
        print(f"  forget and was not regenerated, so it may still contain claims drawn from")
        print(f"  the hidden facts. The MCP server keeps serving it; the specification")
        print(f"  resource and any server started from now on carry a stale notice (a server")
        print(f"  already running built its instructions at startup, so restart it).")
        print(f"  Stale: {', '.join(f.name for f in stale)}")
        print(f"  Regenerate the layers with: baselayer author")
        print(f"  (add --compose only if you also keep the optional brief)")
    else:
        print(f"\n  No authored specification exists yet, so none is stale.")


def _print_stale_spec_warning():
    from baselayer.config import IDENTITY_LAYERS_DIR
    from baselayer.spec_staleness import stale_files, default_spec_files, read_marker

    stale = stale_files(default_spec_files(), IDENTITY_LAYERS_DIR)
    if not stale:
        return
    marker = read_marker(IDENTITY_LAYERS_DIR) or {}
    n = marker.get("facts_forgotten")
    count = f"{n} fact(s)" if n else "Facts"
    print(f"  WARNING: specification is stale. {count} were hidden with `baselayer forget`")
    print(f"  after these files were written: {', '.join(f.name for f in stale)}.")
    print(f"  They may still carry claims drawn from the hidden facts. Regenerate the layers with:")
    print(f"    baselayer author      (add --compose only to rebuild the optional brief)")
    print()


def cmd_provenance(args):
    """Show provenance chain for specification claims."""
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:
        # Check if provenance table exists
        table_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='layer_claim_provenance'"
        ).fetchone()

        if not table_exists:
            print("No provenance data found. Run: baselayer author (provenance is captured at authoring time)")
            return

        if args.claim:
            # Trace a specific claim
            rows = conn.execute("""
                SELECT p.claim_id, p.claim_text, p.fact_id, p.link_method,
                       p.rank_in_claim, p.layer_name, p.layer_version,
                       f.fact_text, f.fact_type, f.knowledge_tier,
                       f.recurrence_count, f.source_conversation_id
                FROM layer_claim_provenance p
                LEFT JOIN memory_facts f ON p.fact_id = f.id
                WHERE UPPER(p.claim_id) = UPPER(?)
                ORDER BY p.rank_in_claim
            """, (args.claim,)).fetchall()

            if not rows:
                print(f"No provenance found for claim '{args.claim}'")
                return

            first = rows[0]
            print(f"\n  Claim: {first['claim_id']}: {first['claim_text'] or '(unnamed)'}")
            print(f"  Layer: {first['layer_name']} ({first['layer_version'] or 'unknown'})")
            print(f"\n  Supporting Facts ({len(rows)}):")

            for r in rows:
                fact_text = r["fact_text"] or "(fact not found in DB)"
                tier = r["knowledge_tier"] or "?"
                rec = r["recurrence_count"] or 0
                print(f"    [{r['rank_in_claim']}] {fact_text[:150]}")
                print(f"        tier: {tier}, recurrence: {rec}, linked via: {r['link_method']}")

                if r["source_conversation_id"]:
                    conv = conn.execute(
                        "SELECT title FROM conversations WHERE id = ?",
                        (r["source_conversation_id"],)
                    ).fetchone()
                    if conv and conv["title"]:
                        print(f"        source: \"{conv['title'][:80]}\"")

        else:
            # Summary mode: show all claims with fact counts
            rows = conn.execute("""
                SELECT layer_name, claim_id, claim_text, COUNT(*) as fact_count,
                       layer_version
                FROM layer_claim_provenance
                GROUP BY layer_name, claim_id
                ORDER BY layer_name,
                  CASE SUBSTR(claim_id, 1, 1)
                    WHEN 'A' THEN 1 WHEN 'M' THEN 2
                    WHEN 'C' THEN 3 WHEN 'P' THEN 4
                    ELSE 5
                  END,
                  CAST(SUBSTR(claim_id, 2) AS INTEGER)
            """).fetchall()

            if not rows:
                print("No provenance entries found.")
                return

            total_facts = sum(r["fact_count"] for r in rows)
            print(f"\n  Provenance Summary ({len(rows)} claims, {total_facts} fact links)")
            print()

            current_layer = None
            for r in rows:
                if r["layer_name"] != current_layer:
                    current_layer = r["layer_name"]
                    print(f"  {current_layer} ({r['layer_version'] or '?'}):")
                claim_text = r["claim_text"] or "(unnamed)"
                print(f"    {r['claim_id']:4s} {claim_text[:60]:60s} ({r['fact_count']} facts)")

            print(f"\n  Use: baselayer provenance --claim A1  (to trace a specific claim)")


def cmd_verify(args):
    """Verify specification layer provenance (vector similarity + claim checks)."""
    from baselayer.config import DATABASE_FILE

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    from baselayer.verify_provenance import (
        vector_audit,
        run_verification,
        run_full_verification,
        run_nli_verification,
        format_vector_results,
        format_claim_results,
        format_coverage_results,
        format_nli_results,
        _check_coverage,
    )

    layer = (args.layer or "all").upper()

    print(f"\n  Base Layer Provenance Verification")
    print(f"  {'=' * 50}")

    if args.generate:
        # Generate vector provenance from scratch (S68)
        from baselayer.verify_provenance import generate_vector_provenance
        if layer == "ALL":
            layers = ["ANCHORS", "CORE", "PREDICTIONS"]
        else:
            layers = [layer]

        for lname in layers:
            print(f"\n  Generating vector provenance for {lname}...")
            results = generate_vector_provenance(lname)
            if not results:
                print(f"  No provenance generated for {lname}")
        return

    elif args.nli:
        # NLI-only mode (DeBERTa entailment check)
        print(f"\n  Running NLI entailment verification...")
        nli_results = run_nli_verification(layer, claim_id_filter=args.claim)
        print(format_nli_results(nli_results))

    elif args.vector:
        # Vector audit only (topic proximity check)
        # S6: pass claim_id_filter so --vector --claim A1 works consistently
        if layer == "ALL":
            layers = ["ANCHORS", "CORE", "PREDICTIONS"]
        else:
            layers = [layer]

        vector_results = {}
        for lname in layers:
            print(f"\n  Running vector audit for {lname}...")
            vr = vector_audit(lname, claim_id_filter=args.claim)
            if vr:
                vector_results[lname] = vr

        if vector_results:
            print(format_vector_results(vector_results))
        else:
            print("  No vector results (no provenance citations or embeddings found)")

    elif args.claims:
        # S9: Claims-only mode (skip vector audit)
        print(f"\n  Running claim verification only (--claims mode)...")
        summary = run_verification(layer, claim_id_filter=args.claim)
        print(format_claim_results(summary))

        # Include coverage when not filtering to a single claim
        if not args.claim:
            coverage = _check_coverage(
                layer if layer != "ALL" else None
            )
            print(format_coverage_results(coverage))

    elif args.claim:
        # Specific claim verification
        print(f"\n  Verifying claim: {args.claim}")
        summary = run_verification(layer, claim_id_filter=args.claim)
        print(format_claim_results(summary))

    else:
        # Full verification (vector + claims)
        result = run_full_verification(layer, claim_id_filter=None)

        if result["vector"]:
            print(format_vector_results(result["vector"]))

        print(format_claim_results(result["claims"]))

        # Coverage (C11)
        if result.get("coverage"):
            print(format_coverage_results(result["coverage"]))

    print()


def cmd_review(args):
    """Interactive fact review: inspect, approve, or flag facts."""
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:
        # Determine what to review
        tier_filter = args.tier
        limit = args.limit or 50

        conditions = ["superseded_by IS NULL"]
        params = []

        if tier_filter:
            conditions.append("knowledge_tier = ?")
            params.append(tier_filter)

        # Safety: WHERE clause is built from a fixed set of parameterized conditions,
        # not from user input. All dynamic values go through ? placeholders.
        where = " AND ".join(conditions)
        params.append(limit)

        rows = conn.execute(
            "SELECT id, fact_text, category, knowledge_tier, fact_type,"
            "       commitment_depth, recurrence_count, significance_score"
            " FROM memory_facts"
            " WHERE " + where +
            " ORDER BY"
            "   CASE knowledge_tier"
            "     WHEN 'identity' THEN 1"
            "     WHEN 'situational' THEN 2"
            "     WHEN 'context' THEN 3"
            "     ELSE 4"
            "   END,"
            "   significance_score DESC"
            " LIMIT ?",
            params
        ).fetchall()

        if not rows:
            print("No facts to review.")
            return

        print(f"\n  Base Layer Fact Review")
        print(f"  {'='*50}")
        print(f"  Showing {len(rows)} facts{f' (tier: {tier_filter})' if tier_filter else ''}")
        print(f"  Commands: [enter]=next, d=delete, f=flag, q=quit\n")

        removed = []
        flagged = 0
        reviewed = 0

        for i, r in enumerate(rows):
            tier = r["knowledge_tier"] or "?"
            ftype = r["fact_type"] or "?"
            depth = r["commitment_depth"] or "?"
            cat = r["category"] or "?"
            rec = r["recurrence_count"] or 0
            sig = r["significance_score"] or 0

            print(f"  [{i+1}/{len(rows)}] {r['fact_text']}")
            print(f"    tier={tier}  type={ftype}  depth={depth}  cat={cat}  rec={rec}  sig={sig:.1f}")

            try:
                action = input("    > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\n  Quitting.")
                break

            if action == "q":
                break
            elif action == "d":
                with conn:
                    conn.execute("""
                        UPDATE memory_facts
                        SET superseded_by = 'user_review', updated_at = ?
                        WHERE id = ?
                    """, (time.time(), r["id"]))
                removed.append(r["id"])
                print("    Hidden.")
            elif action == "f":
                try:
                    note = input("    Flag note: ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\n  Quitting; this fact was not flagged.")
                    break
                with conn:
                    conn.execute("""
                        INSERT OR REPLACE INTO user_corrections
                        (id, correction_type, original_fact_id, original_fact_text,
                         annotation, created_at)
                        VALUES (?, 'flag', ?, ?, ?, ?)
                    """, (r["id"] + "_flag", r["id"], r["fact_text"], note, time.time()))
                flagged += 1
                print("    Flagged.")
            else:
                reviewed += 1

            print()

        print(f"\n  Review complete: {reviewed} kept, {len(removed)} hidden, {flagged} flagged")

    # As `forget` does: a hidden fact must not be found by meaning, or make a restated one look
    # like a duplicate, and the layers written from it are now out of date.
    if removed:
        _delete_vectors(removed)
        _mark_spec_stale_after_forget(len(removed), "review")


def cmd_journal(args):
    """Guided journal prompts for fast identity building (cold start)."""
    import time
    import uuid
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    # Journal prompts designed to elicit identity-rich responses.
    # Order matters: start broad, go deep, end with forward-looking.
    JOURNAL_PROMPTS = [
        {
            "id": "who",
            "prompt": "Describe yourself in a few sentences: who are you, what do you do, and what matters most to you?",
            "category": "identity",
        },
        {
            "id": "relationships",
            "prompt": "Who are the most important people in your life? What role does each play?",
            "category": "relationships",
        },
        {
            "id": "values",
            "prompt": "What do you believe strongly that most people would disagree with? What principles guide your decisions?",
            "category": "values",
        },
        {
            "id": "work",
            "prompt": "What are you building or working on right now? What's your professional background?",
            "category": "career",
        },
        {
            "id": "patterns",
            "prompt": "What are your recurring struggles or bad habits? When do you tend to fail, and how do you recover?",
            "category": "behavioral",
        },
        {
            "id": "interests",
            "prompt": "What do you spend your time on outside of work? What are your hobbies, passions, or obsessions?",
            "category": "interests",
        },
        {
            "id": "formative",
            "prompt": "What's a defining experience that shaped who you are today? Something that fundamentally changed how you see the world?",
            "category": "formative",
        },
        {
            "id": "future",
            "prompt": "Where are you headed? What are you trying to become or achieve in the next few years?",
            "category": "goals",
        },
    ]

    with contextlib.closing(get_db()) as conn:
        print(f"\n  Base Layer Journal: Identity Onboarding")
        print(f"  {'='*50}")
        print(f"  Answer these questions to quickly build your identity profile.")
        print(f"  Write naturally; more detail means better identity quality.")
        print(f"  Press enter to skip a question, type 'quit' to stop.\n")

        entries = []
        stop = False
        for i, jp in enumerate(JOURNAL_PROMPTS):
            print(f"  [{i+1}/{len(JOURNAL_PROMPTS)}] {jp['prompt']}")
            print()

            lines = []
            print("  (Type your response. Enter a blank line when done.)")
            while True:
                try:
                    line = input("  > ")
                except (EOFError, KeyboardInterrupt):
                    print("\n  Quitting.")
                    stop = True
                    break
                if line.strip().lower() == "quit":
                    stop = True
                    break
                if line.strip() == "" and lines:
                    break
                if line.strip() == "" and not lines:
                    # Skip this prompt
                    break
                lines.append(line)

            if lines:
                text = "\n".join(lines)
                entries.append({"id": jp["id"], "category": jp["category"], "text": text})
                print(f"    Saved ({len(text)} chars)\n")
            else:
                print(f"    Skipped\n")

            if stop:
                break

        if not entries:
            print("  No entries written. Come back anytime: baselayer journal")
            return

        # Store as a journal conversation
        now = time.time()
        conv_id = f"journal_{int(now)}"
        with conn:
            conn.execute("""
                INSERT INTO conversations (id, title, created_at, updated_at, message_count, source)
                VALUES (?, ?, ?, ?, ?, 'journal')
            """, (conv_id, "Identity Journal", now, now, len(entries)))

            for i, entry in enumerate(entries):
                msg_id = str(uuid.uuid4())
                # Store as user message with category prefix for extraction
                tagged_text = f"[{entry['category']}] {entry['text']}"
                conn.execute("""
                    INSERT INTO messages (id, conversation_id, role, content_text, content_type,
                                          sequence_order, created_at)
                    VALUES (?, ?, 'user', ?, 'text', ?, ?)
                """, (msg_id, conv_id, tagged_text, i, now))

        print(f"\n  {'='*50}")
        print(f"  Saved {len(entries)} journal entries as conversation '{conv_id}'")
        print(f"\n  Next steps:")
        print(f"    1. Extract facts:  baselayer extract")
        print(f"    2. Author layers:  baselayer author")
        print(f"    3. Start MCP:      baselayer-mcp")
        print(f"    (Optional: 'baselayer compose' adds a unified prose brief.)")
        print(f"\n  Tip: Journal entries are the highest quality input for identity.")
        print(f"  Run 'baselayer journal' again anytime to add more.\n")


def _run_traceability():
    """Post-authoring traceability: tier facts, generate embeddings, build provenance, detect tensions.

    These steps don't change the specification output. They build the audit trail
    that makes every claim inspectable. Cost: ~$0.05 per subject (Haiku for tensions).
    """
    import sqlite3
    from baselayer.config import DATABASE_FILE, VECTORS_DIR, PROJECT_ROOT

    if not DATABASE_FILE.exists():
        print("  No database found, skipping traceability.")
        return

    conn = sqlite3.connect(str(DATABASE_FILE))

    # 5a: Rule-based tiering (predicate -> knowledge_tier).
    # Shared with batch_extract.run_process via tier_facts_by_predicate so both
    # extraction paths tier identically. Idempotent: only touches untiered
    # facts, so calling it here after the batch path already tiered is a no-op.
    print("  5a. Tiering facts by predicate...")
    from baselayer.extract_facts import tier_facts_by_predicate
    id_count, ctx_count = tier_facts_by_predicate(conn)
    conn.commit()
    print(f"      {id_count} -> identity, {ctx_count} -> contextual")

    # 5b: Make sure every active fact has a vector in `memory_facts`, which 5c queries.
    # This used to call cmd_embed when fewer than 90% of fact rows had vectors; cmd_embed embeds
    # MESSAGES into the `messages` collection, so it could never raise the fact-vector count, and
    # its denominator counted forgotten and superseded rows too. Now the missing active facts
    # are embedded by id, and nothing else is touched.
    print("  5b. Checking fact embeddings...")
    try:
        import chromadb  # noqa: F401  (presence check)
        from baselayer.config import get_chroma_client as _chroma_client_for
        from baselayer.extract_facts import embed_missing_facts, _collection_ids
        client = _chroma_client_for(VECTORS_DIR)
        collection = client.get_or_create_collection(
            "memory_facts",
            metadata={"description": "Extracted personal facts (AUDN pipeline)",
                      "hnsw:space": "cosine"})
        active = conn.execute(
            "SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL").fetchone()[0]
        active_ids = {r[0] for r in conn.execute(
            "SELECT id FROM memory_facts WHERE superseded_by IS NULL")}
        missing = len(active_ids - _collection_ids(collection))
        if not missing:
            print(f"      {active}/{active} active facts embedded. Skipping.")
        else:
            from baselayer.api_client import get_embedding_model
            model = get_embedding_model()
            if model is None:
                print(f"      {missing} of {active} active facts have no vector, and "
                      f"sentence-transformers is not available; provenance will not see them.")
            else:
                added = embed_missing_facts(conn, collection, model)
                print(f"      {added} of {active} active facts had no vector; embedded them.")
    except ImportError:
        print("      chromadb not installed, skipping embeddings.")
    except Exception as e:
        print(f"      Fact embedding check failed ({type(e).__name__}: {e}); 5c may run on an "
              f"incomplete index.")

    # 5c: Vector provenance (embedding similarity traces for each layer claim)
    print("  5c. Generating vector provenance...")
    try:
        from sentence_transformers import SentenceTransformer
        from baselayer.config import EMBEDDING_MODEL
        import baselayer.api_client as ac
        if ac._embedding_model is None:
            ac._embedding_model = SentenceTransformer(EMBEDDING_MODEL)

        from baselayer.verify_provenance import generate_vector_provenance, _reset_chroma_cache
        _reset_chroma_cache()

        total_links = 0
        for layer in ["ANCHORS", "CORE", "PREDICTIONS"]:
            results = generate_vector_provenance(layer)
            links = sum(len(r.get("fact_ids", [])) for r in results)
            total_links += links
            print(f"      {layer}: {len(results)} claims, {links} fact links")
        print(f"      Total: {total_links} provenance links")
    except ImportError as e:
        print(f"      sentence_transformers not available: {e}")
    except Exception as e:
        print(f"      Provenance error: {e}")

    # 5d: Tension detection (embedding pairs + Haiku classification)
    print("  5d. Detecting tensions...")
    try:
        from baselayer import detect_contradictions as dc
        from baselayer.config import get_db
        import contextlib

        with contextlib.closing(get_db()) as tconn:
            facts = dc.load_facts(tconn)
            if len(facts) >= 2:
                embeddings = dc.embed_facts(facts)
                candidates = dc.find_candidate_pairs(facts, embeddings, threshold=0.45)
                max_pairs = min(len(candidates), 30)
                tensions_found = unread = 0
                for pair in candidates[:max_pairs]:
                    fa, fb = pair["fact_a"], pair["fact_b"]
                    result = dc.classify_pair_haiku(
                        fa["fact_text"], fb["fact_text"],
                        fa.get("predicate", "unknown"), fb.get("predicate", "unknown")
                    )
                    if result.get("verdict") in ("CONTRADICTION", "TENSION"):
                        tensions_found += 1
                    elif result.get("verdict") == dc.NOT_CLASSIFIED:
                        unread += 1
                print(f"      {tensions_found} tensions found from {max_pairs - unread} candidates")
                if unread:
                    print(f"      WARNING: {unread} of {max_pairs} candidates could not be "
                          f"classified (the call failed), so they are not counted as consistent.")
            else:
                print(f"      Too few facts ({len(facts)}) for tension detection")
    except ImportError as e:
        print(f"      Tension detection unavailable: {e}")
    except Exception as e:
        print(f"      Tension error: {e}")

    conn.close()
    print("  Traceability complete.\n")


def cmd_pipeline(args):
    """S98 Phase 4: Unified pipeline: one command, all gates enforced.

    Usage:
        baselayer pipeline <subject_id>          # V1: fresh run
        baselayer pipeline <subject_id> --v2     # V2: re-extract with expanded corpus
    """
    import sqlite3 as _sql

    subject_id = args.subject_id
    v2_mode = getattr(args, 'v2', False)

    _check_api_key()
    _check_pipeline_lock()

    # S98: Check model freshness on every pipeline run
    from baselayer.config import check_model_freshness
    check_model_freshness()

    # Resolve subject from registry
    from baselayer.config import DATABASE_FILE
    main_db = DATABASE_FILE
    if not main_db.exists():
        print("Error: No database. Run 'baselayer init' first.")
        sys.exit(1)

    conn = _sql.connect(str(main_db))
    conn.row_factory = _sql.Row
    subject = conn.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    conn.close()

    if not subject:
        print(f"Error: Subject '{subject_id}' not found in registry.")
        print(f"Run 'baselayer subject list' to see available subjects.")
        sys.exit(1)

    env_dir = subject["environment_dir"]
    source_dir_name = subject["source_dir"]
    doc_mode = bool(subject["document_mode"])
    name = subject["name"]

    # Resolve paths
    from baselayer.seed_industry import ANTHROPIC_ROOT
    memory_dir = ANTHROPIC_ROOT / "subjects" / env_dir
    if not memory_dir.exists():
        memory_dir = ANTHROPIC_ROOT / env_dir

    # Find source directory
    source_dir = None
    if source_dir_name:
        source_dir = ANTHROPIC_ROOT / "memory_system" / "data" / source_dir_name
    else:
        # Try common patterns
        for pattern in [f"{subject_id}_source", f"{subject_id.replace('_', '_')}_source"]:
            candidate = ANTHROPIC_ROOT / "memory_system" / "data" / pattern
            if candidate.exists():
                source_dir = candidate
                break

    print(f"\n{'='*60}")
    print(f"  Base Layer Pipeline: {name}")
    print(f"  Mode: {'V2 (re-extract)' if v2_mode else 'V1 (fresh)'}")
    print(f"  Memory: {memory_dir}")
    print(f"  Source: {source_dir or 'N/A'}")
    print(f"  Document mode: {'Yes' if doc_mode else 'No'}")
    print(f"{'='*60}\n")

    if not memory_dir.exists():
        print(f"Error: Memory directory not found: {memory_dir}")
        sys.exit(1)

    # V2: Check manifest + snapshot + clear
    if v2_mode:
        if source_dir:
            _check_manifest(subject_id, str(source_dir))

        print(f"  V2 mode: Creating snapshot before clearing...")
        _snapshot_before_clear(memory_dir=str(memory_dir))

        # Clear extraction data (both SQLite + ChromaDB per S65)
        os.environ["MEMORY_SYSTEM_ROOT"] = str(memory_dir)
        from baselayer.config import DATABASE_FILE as SUBJ_DB
        # Re-resolve after env change
        from importlib import reload
        import baselayer.config as _cfg
        reload(_cfg)

        import baselayer.extract_facts as ef
        sys.argv = ["extract_facts.py", "--reset"]
        ef.main()
        print(f"  V2: Extraction data cleared.")

    # Set environment for this subject
    os.environ["MEMORY_SYSTEM_ROOT"] = str(memory_dir)
    from importlib import reload
    import baselayer.config as _cfg
    reload(_cfg)

    # Init DB if needed
    from baselayer.config import DATABASE_FILE as SUBJ_DB_FILE
    if not SUBJ_DB_FILE.exists():
        print(f"  Initializing database...")
        from baselayer.init_database import init_database
        init_database(SUBJ_DB_FILE)

    # Step 1: Import, always, through the importer's dedup. This used to skip import
    # whenever any conversation existed (outside --v2), so files added to the source
    # directory were never imported while the run still re-extracted and re-authored.
    total_before, _ = _conversation_counts(SUBJ_DB_FILE)
    if source_dir and source_dir.exists():
        print(f"\n  Step 1: Importing from {source_dir.name}...")
        # Create a minimal args object for cmd_import
        class _ImportArgs:
            file = str(source_dir)
            source = "text"
            document_mode = doc_mode
            subject = name
            force = False
        cmd_import(_ImportArgs())
    else:
        print(f"  No source directory; skipping import.")

    total_after, pending = _conversation_counts(SUBJ_DB_FILE)
    # --v2 clears extraction first, so everything is pending and the run always proceeds.
    if not _should_continue_after_import(
            total_after - total_before, pending, total_after,
            source_dir.name if source_dir else subject_id,
            getattr(args, "reauthor", False),
            rerun_hint=f"baselayer pipeline {subject_id} --reauthor"):
        return

    # Step 2: Extract (batch API: 50% cheaper, ~1hr turnaround)
    print(f"\n  Step 2: Extracting facts (batch API)...")
    _pipeline_batch_extract(doc_mode)

    # Gates before authoring
    print(f"\n  Checking gates...")
    _check_extraction_complete()
    _check_fact_floor()

    # Step 3: Author layers
    print(f"\n  Step 3: Authoring the three specification layers...")
    import baselayer.author_layers as author_layers
    sys.argv = ["author_layers.py", "--generate", "all"]
    author_layers.main()

    # Step 4: Compose brief
    print(f"\n  Step 4: Composing unified brief...")
    from baselayer.agent_pipeline import compose_unified_brief, store_unified_brief
    brief = compose_unified_brief()
    if brief:
        store_unified_brief(None, brief)
        print(f"  Brief composed: {len(brief)} chars")
    else:
        print(f"  Composition failed.")
        sys.exit(1)

    # Update registry
    if source_dir:
        _update_manifest(subject_id, str(source_dir))

    # Update version + fact count in subjects table
    conn = _sql.connect(str(main_db))
    _subj_conn = _sql.connect(str(SUBJ_DB_FILE))
    fact_count = _subj_conn.execute("SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL").fetchone()[0]
    _subj_conn.close()

    new_version = f"V{(int(subject['version'].replace('V', '')) if subject['version'] else 1) + (1 if v2_mode else 0)}"
    conn.execute(
        "UPDATE subjects SET fact_count=?, version=?, status='complete', updated_at=datetime('now') WHERE id=?",
        (fact_count, new_version, subject_id)
    )
    conn.commit()
    conn.close()

    print(f"\n{'='*60}")
    print(f"  Pipeline complete: {name}")
    print(f"  Facts: {fact_count} | Version: {new_version}")
    print(f"{'='*60}\n")


# import --source values -> the value import actually writes to conversations.source.
# Only text differs today; the map exists so the next divergence is a one-line change here
# rather than another silent zero-fact run.
_IMPORT_TO_STORED_SOURCE = {"text": "text_file"}


def _conversation_counts(db_path):
    """(total conversations, conversations not yet extracted) in one database. A chat the
    extraction path will never take (too short, see too_short_for_extraction) is not waiting for
    anything: counted as waiting, it made every later run look unfinished and author again."""
    import sqlite3 as _sql
    from baselayer.extract_facts import too_short_for_extraction
    with contextlib.closing(_sql.connect(str(db_path))) as conn:
        total = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM conversations"
            " WHERE id NOT IN (SELECT conversation_id FROM extraction_log)"
        ).fetchone()[0]
        return total, pending - too_short_for_extraction(conn)


def _specification_complete():
    """True when the three layers exist (config read at call time). They are the specification;
    `run` does not write the optional brief, so requiring it made every rerun author again."""
    import baselayer.config as cfg
    return all(f.exists() for f in (cfg.ANCHORS_LAYER_FILE, cfg.CORE_LAYER_FILE,
                                    cfg.PREDICTIONS_LAYER_FILE))


def _pipeline_batch_extract(doc_mode, poll_seconds=30):
    """pipeline step 2: submit an incremental batch, wait for THAT batch, process it.

    run_submit returns the id it submitted, None when there was nothing to submit, and exits
    non-zero on a refusal or a failed submission. The wait and the process are keyed on the
    returned id: this step used to poll whatever batch_state.json held, so with nothing new to
    submit it found the previous batch (status completed) and processed it again."""
    import time as _time
    import baselayer.batch_extract as batch_extract

    batch_id = batch_extract.run_submit(document_mode=doc_mode, skip_extracted=True)
    if batch_id is None:
        print(f"  No new conversations to extract.")
        return

    while True:
        state = batch_extract._load_batch_state()
        if not state or state.get("batch_id") != batch_id:
            print(f"  Batch state no longer names batch {batch_id}; not processing anything.")
            return
        if state.get("status") in ("completed", "failed", "expired", "ended"):
            break
        try:
            from baselayer.api_client import get_anthropic_client
            client = get_anthropic_client()
            batch = client.messages.batches.retrieve(batch_id)
            status = batch.processing_status
            counts = batch.request_counts
            processing = getattr(counts, 'processing', 0)
            succeeded = getattr(counts, 'succeeded', 0)
            total = state.get("total_requests", 0)
            print(f"  Batch: {status}: {succeeded}/{total} succeeded, {processing} processing")
            if status == "ended":
                state["status"] = "ended"
                batch_extract._save_batch_state(state)
                break
        except Exception as e:
            print(f"  Status check error: {e}")
        _time.sleep(poll_seconds)

    if state.get("status") in ("ended", "completed"):
        print(f"\n  Processing batch results...")
        batch_extract.run_process(resume=True)
    else:
        print(f"  Batch extraction did not complete. Status: {state.get('status')}")
        # --resume, never a bare --process: this batch was submitted incrementally, and a bare
        # --process first deletes every extracted fact (batch_extract refuses it).
        print(f"  Run 'baselayer batch-extract --status' to check, then "
              f"'baselayer batch-extract --process --resume' when ready.")


def _should_continue_after_import(new, pending, total, source_label, reauthor, rerun_hint):
    """Decide whether a one-command run proceeds past import, and say why either way.

    Proceeds when the import added conversations, when earlier conversations are still
    waiting for extraction (for example a run cancelled at the cost prompt), when no
    complete specification exists yet (a previous run was interrupted or failed after
    extraction), or when the caller asked for --reauthor. Otherwise nothing has changed
    since the last specification was built, so extraction would do nothing and authoring
    would spend API budget to regenerate the same inputs. Stop, and say so, before the
    cost estimate.
    """
    if total == 0:
        print(f"\n  Nothing was imported from {source_label}, and the database has no"
              f" conversations. Stopping before extraction; no API budget was spent.")
        return False
    if new > 0:
        print(f"\n  Imported {new} new conversation(s) from {source_label} ({total} total).")
        return True
    if pending > 0:
        print(f"\n  Nothing new imported from {source_label}. {pending} conversation(s)"
              f" imported earlier have not been extracted yet; continuing with those.")
        return True
    if not _specification_complete():
        print(f"\n  Nothing new imported from {source_label}, but no complete specification"
              f" exists yet (an earlier run stopped after extraction); authoring it now.")
        return True
    if reauthor:
        print(f"\n  Nothing new imported from {source_label}. --reauthor given;"
              f" regenerating the specification from the existing {total} conversation(s).")
        return True
    print(f"\n  Nothing new imported from {source_label}: its content is already in the"
          f" database ({total} conversation(s), all extracted).")
    print(f"  Stopping before extraction and authoring, so no API budget was spent.")
    print(f"  To regenerate the specification from the existing data anyway:")
    print(f"    {rerun_hint}")
    return False


def cmd_run(args):
    """One-command pipeline (4 steps): import -> extract -> author -> traceability.

    Fact vectors are written during extraction. The traceability step tiers facts, runs an
    embedding check, builds vector provenance and checks facts for tensions. It does not
    compose a unified brief: that is optional and separate (`baselayer compose`). See
    docs/PIPELINE.md.
    """
    from baselayer.config import DATABASE_FILE, database_initialized

    file_path = args.file
    if not Path(file_path).exists():
        print(f"Error: File not found: {file_path}")
        sys.exit(1)

    _check_api_key()

    # Step 0: Init (if needed). database_initialized(), not DATABASE_FILE.exists():
    # a failed import leaves a zero-table memory.db, and skipping init over it would
    # crash the conversation count below with "no such table".
    if not database_initialized():
        print(f"\n{'='*60}")
        print(f"  Initializing Base Layer")
        print(f"{'='*60}\n")
        cmd_init(args)
        if not database_initialized():
            # cmd_init exits non-zero on cancellation itself; this is a backstop.
            print("Initialization did not complete.")
            sys.exit(1)
    else:
        print(f"\n  Database exists. Skipping init.")

    # Step 1: Import, ALWAYS, through the importer's own dedup (conversation id, plus
    # content for text and JSON files). This used to skip import whenever any
    # conversation existed, so a second `run` with a new file never imported it, then
    # re-authored (API spend) and printed "Done" over a specification that excluded the
    # file the user named. Re-running on an unchanged file is safe: nothing is inserted.
    print(f"\n{'='*60}")
    print(f"  Step 1/4: Importing data")
    print(f"{'='*60}\n")
    total_before, _ = _conversation_counts(DATABASE_FILE)
    cmd_import(args)
    total_after, pending = _conversation_counts(DATABASE_FILE)
    new = total_after - total_before

    if not _should_continue_after_import(new, pending, total_after, file_path,
                                         getattr(args, "reauthor", False),
                                         rerun_hint=f"baselayer run {file_path} --reauthor"):
        return

    # Cost estimate + confirm
    print(f"\n{'='*60}")
    print(f"  Cost estimate")
    print(f"{'='*60}\n")
    cmd_estimate(args)

    if not args.yes:
        try:
            confirm = input("\n  Proceed with extraction? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            confirm = "n"
        if confirm == "n":
            print("  Cancelled. Your data is imported; run 'baselayer extract' when ready.")
            return

    # Step 2: Extract
    print(f"\n{'='*60}")
    print(f"  Step 2/4: Extracting facts")
    print(f"{'='*60}\n")
    if getattr(args, 'document_mode', False):
        import baselayer.extract_facts as extract_facts
        argv = ["extract_facts.py", "--document-mode"]
        if args.limit:
            argv.extend(["--limit", str(args.limit)])
        sys.argv = argv
        extract_facts.main()
    else:
        cmd_extract(args)

    # The chunk ledger: quarantined chunks are parts of the corpus no fact came from.
    # Authoring over them needs --accept-gaps, which stamps them into every layer.
    _coverage_gate(args)

    # Step 3: Author (3 layers, no review). No compose: the unified brief is optional and
    # separate (`baselayer compose`).
    print(f"\n{'='*60}")
    print(f"  Step 3/4: Authoring the three specification layers")
    print(f"{'='*60}\n")
    args.layer = None
    args.no_citations = False
    args.compose = False
    cmd_author(args)

    # Step 4: Traceability (tier + embed + provenance + tensions)
    print(f"\n{'='*60}")
    print(f"  Step 4/4: Building traceability infrastructure")
    print(f"{'='*60}\n")
    _run_traceability()

    # Done: the specification is the three layers. A brief exists only if one was composed
    # separately (`baselayer compose`).
    from baselayer.config import PROJECT_ROOT, ANCHORS_LAYER_FILE, CORE_LAYER_FILE, \
        PREDICTIONS_LAYER_FILE
    layer_files = [f for f in (ANCHORS_LAYER_FILE, CORE_LAYER_FILE, PREDICTIONS_LAYER_FILE)
                   if f.exists()]
    brief_path = PROJECT_ROOT / "data" / "identity_layers" / "brief_v5_clean.md"
    if layer_files:
        print(f"\n{'='*60}")
        print(f"  Done! Your specification is ready.")
        print(f"{'='*60}")
        for f in layer_files:
            print(f"  Layer: {f}")
        print(f"\n  Next steps:")
        print(f"    Add to Claude:    {_mcp_add_hint()}")
        print(f"    Review facts:     baselayer review")
        print(f"    Optional brief:   baselayer compose  (a unified prose brief from the layers)")
    elif brief_path.exists():
        brief_text = brief_path.read_text(encoding="utf-8")
        # Strip YAML header
        if brief_text.startswith("---"):
            end = brief_text.find("---", 3)
            if end > 0:
                brief_text = brief_text[end + 3:].strip()
        if brief_text.startswith("## Injectable Block"):
            brief_text = brief_text[len("## Injectable Block"):].strip()

        print(f"\n{'='*60}")
        print(f"  Done! Your specification is ready.")
        print(f"{'='*60}")
        print(f"\n  File: {brief_path}")
        print(f"  Length: {len(brief_text)} chars (~{len(brief_text) // 4} tokens)")
        print(f"\n  Preview (first 500 chars):")
        print(f"  {'-'*40}")
        for line in brief_text[:500].split("\n"):
            print(f"  {line}")
        print(f"  {'-'*40}")
        print(f"\n  Next steps:")
        print(f"    View full brief:  cat {brief_path}")
        print(f"    Add to Claude:    {_mcp_add_hint()}")
        print(f"    Review facts:     baselayer review")
    else:
        print(f"\n  Pipeline complete but no specification layer was generated.")
        print(f"  Run 'baselayer stats' to check your data.")


def _coverage_gate(args):
    """Before `baselayer run` authors: refuse while the chunk ledger holds a pending or failed
    chunk (the extraction is not finished), and refuse over quarantined chunks unless the run
    was given --accept-gaps. The gaps are stated in a manifest beside the layers
    (`coverage_gaps_<spec_run_id>.json`, with whether they were accepted), never in the layer
    text; each layer's frontmatter points to it. Legacy extraction has no ledger; there, a
    conversation whose extraction failed is logged with -1, and the same flag accepts it."""
    import baselayer.extract_facts as extract_facts
    from baselayer import chunk_ledger as _cl
    with contextlib.closing(extract_facts.get_db()) as conn:
        counts = _cl.status_counts(conn)
        gaps = _cl.coverage_gaps(conn)
        n_errored = conn.execute("SELECT COUNT(*) FROM extraction_log "
                                 "WHERE facts_extracted = -1").fetchone()[0]
    if n_errored:
        print(f"\n  {n_errored} conversation(s) could not be extracted, so nothing in them can "
              f"reach the specification.")
        if not getattr(args, "accept_gaps", False):
            print("  Not authoring without them. Try them again with "
                  "`baselayer extract --retry-errors` and then run this command again, or author "
                  "without them: `baselayer run ... --accept-gaps`.")
            sys.exit(1)
        print("  Accepted (--accept-gaps): authoring proceeds without them.")
    n_open = counts["pending"] + counts["failed"]
    if n_open:
        print(f"\nError: {n_open} chunk(s) are still pending or failed in the chunk ledger; "
              f"the extraction is not finished. Run `baselayer extract` again (it runs only "
              f"them), or see `baselayer chunks list --status open`.")
        sys.exit(1)
    if not gaps:
        return
    convs = len({g["conversation_id"] for g in gaps})
    print(f"\n  {len(gaps)} quarantined chunk(s) in {convs} conversation(s): no fact was "
          f"extracted from them.")
    for g in gaps[:20]:
        print(f"    {g['block_id']}  {g['conversation_id']}  {g['reason']}  "
              f"[{g['last_error']}]")
    if len(gaps) > 20:
        print(f"    ... and {len(gaps) - 20} more (`baselayer chunks list --review`)")
    if not getattr(args, "accept_gaps", False):
        print("\n  Not authoring over these gaps. Either requeue them "
              "(`baselayer chunks retry <block_id>`, then `baselayer extract`), or accept them: "
              "`baselayer run ... --accept-gaps` authors and states them in a gaps manifest "
              "beside the layers (`coverage_gaps_<spec_run_id>.json`).")
        sys.exit(1)
    import baselayer.author_layers as author_layers
    author_layers.COVERAGE_GAPS_ACCEPTED = True
    print("  Accepted (--accept-gaps): authoring proceeds; the gaps manifest beside the layers "
          "lists them and each layer's frontmatter points to it.")


def cmd_chunks(args):
    """The chunk ledger of a turn-contract extraction (`extraction_chunks`): list chunks by
    status, requeue failed or quarantined ones, or quarantine one by hand."""
    import baselayer.extract_facts as extract_facts
    from baselayer import chunk_ledger as _cl
    with contextlib.closing(extract_facts.get_db()) as conn:
        configured = extract_facts._extraction_model_name()
        if args.action == "list" and getattr(args, "backlog", False):
            # read-only: work with no recorded model takes it from its facts' stamps (mixed
            # when they disagree, 'unknown' when none carries one); nothing is rewritten
            items = _cl.model_backlog(conn, configured)
            k = _cl.backlog_counts(items)
            print(f"  Model backlog against the configured model {configured}: {len(items)} "
                  f"done block(s) ({k['known']} known by another model, {k['mixed']} mixed, "
                  f"{k['unknown']} unknown; {k['from_facts']} read from fact stamps), "
                  f"{sum(1 for i in items if not i['acknowledged_at'])} not "
                  f"acknowledged. Nothing re-runs them.")
            if items:
                print(f"  {'block_id':<16}  {'model':<28} {'via':<6} {'facts':>5}  "
                      f"conversation / kind / acknowledged")
            for i in items[:args.limit] if args.limit else items:
                ack = (time.strftime("acknowledged %Y-%m-%d %H:%M",
                                     time.localtime(i["acknowledged_at"]))
                       if i["acknowledged_at"] else "not acknowledged")
                mix = (" [" + ", ".join(f"{m} {n}" for m, n in sorted(i["models"].items())) + "]"
                       if i["model"].startswith("mixed(") and i.get("models") else "")
                print(f"  {i['block_id']:<16}  {i['model']:<28} {i['model_source']:<6} "
                      f"{i['facts_stored']:>5}  {i['conversation_id']}  {i['kind']}  {ack}{mix}")
            if args.limit and len(items) > args.limit:
                print(f"  ... and {len(items) - args.limit} more (--limit)")
            return
        if args.action == "list" and getattr(args, "review", False):
            # read-only: every quarantined chunk with WHY it failed, then every request to
            # re-extract an already extracted conversation. Nothing acts on either.
            gaps = _cl.coverage_gaps(conn) if _cl.table_exists(conn) else []
            print(f"  Review backlog: {len(gaps)} quarantined chunk(s) in "
                  f"{len({g['conversation_id'] for g in gaps})} partial conversation(s); "
                  f"nothing re-runs them (`baselayer chunks retry <block_id>` requeues one).")
            if gaps:
                print(f"  {'block_id':<16}  {'why':<16} {'att':>3} {'turns':>5}  "
                      f"conversation / model / error")
            for g in gaps:
                print(f"  {g['block_id']:<16}  {g['reason']:<16} {g['attempts']:>3} "
                      f"{g['body_turns']:>5}  {g['conversation_id']}  {g['model'] or '?'}  "
                      f"[{g['last_error']}]")
            revs = _cl.list_reviews(conn)
            print(f"  {len(revs)} request(s) to re-extract an already extracted conversation; "
                  f"nothing acts on them.")
            for r in revs:
                at = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["requested_at"]))
                print(f"  {at}  {r['conversation_id']}  via {r['via'] or '?'}"
                      + (f"  block {r['block_id']}" if r.get("block_id") else "")
                      + (f"  [{r['reason']}]" if r["reason"] else ""))
            return
        if args.action != "list" or _cl.table_exists(conn, _cl.OLD_FAILED_TABLE):
            migrated = _cl.ensure_ledger(conn)
            if migrated:
                print(f"  Migrated {migrated} row(s) from {_cl.OLD_FAILED_TABLE}.")
        if not _cl.table_exists(conn):
            print("  No chunk ledger in this corpus (no turn-contract extraction has run "
                  "with it). Conversations in extraction_log count as done.")
            return

        def resolve(prefixes):
            ids = []
            for p in prefixes:
                hits = [r[0] for r in conn.execute(
                    f"SELECT block_id FROM {_cl.LEDGER_TABLE} WHERE block_id LIKE ?",
                    (p + "%",))]
                if len(hits) != 1:
                    print(f"Error: block id '{p}' matches {len(hits)} chunk(s); give more of it.")
                    sys.exit(1)
                ids.append(hits[0])
            return ids

        if args.action == "list":
            counts = _cl.status_counts(conn)
            print("  " + " | ".join(f"{k} {v}" for k, v in counts.items()))
            rows = _cl.list_rows(conn, status=args.status, conv_id=args.conv_id,
                                 limit=args.limit)
            if rows:
                print(f"  {'block_id':<16}  {'status':<11} {'att':>3} {'facts':>5} "
                      f"{'turns':>5} {'budget':>6}  conversation / last error")
            for r in rows:
                key = "legacy block" if r["chunk_key"] == _cl.LEGACY_KEY else ""
                print(f"  {r['block_id']:<16}  {r['status']:<11} {r['attempts']:>3} "
                      f"{r['facts_stored']:>5} {_cl.body_turn_count(r['chunk_key']):>5} "
                      f"{r['input_char_budget']:>6}  {r['conversation_id']} {key}"
                      + (f"  [{r['last_error']}]" if r["last_error"] else ""))
            return
        if args.action == "retry":
            ids = resolve(args.block_ids)
            if args.all_quarantined:
                ids += [r["block_id"] for r in _cl.list_rows(conn, status="quarantined")]
            if not ids and not args.conv_id:
                print("Error: name block ids, --conv-id or --all-quarantined.")
                sys.exit(1)
            # A done legacy block is a whole migrated conversation: never requeued (design
            # decision 2026-09-29). It becomes a review request, like naming a finished conversation;
            # its facts stay in use and every other named chunk is still requeued.
            legacy = _cl.done_legacy_blocks(conn, ids)
            for bid, cid in legacy:
                _cl.record_review(conn, cid, reason=args.reason, via="chunks retry",
                                  block_id=bid)
            lset = {b for b, _ in legacy}
            n = _cl.requeue(conn, block_ids=[i for i in ids if i not in lset],
                            conv_id=args.conv_id)
            conn.commit()
            if legacy:
                print(f"  Not re-extracted, recorded for review: {len(legacy)} legacy block(s) "
                      f"of an already extracted conversation ("
                      + ", ".join(f"{cid} {bid}" for bid, cid in legacy)
                      + "). Their facts stay in use (`baselayer chunks list --review`).")
            if n or len(legacy) < len(ids) or args.conv_id:
                print(f"  Requeued {n} chunk(s) as pending, attempts reset. The next "
                      f"`baselayer extract` (or incremental batch submit) runs them.")
            return
        if args.action == "quarantine":
            ids = resolve(args.block_ids)
            n = sum(_cl.quarantine(conn, bid, args.reason) for bid in ids)
            for cid in {r[0] for r in conn.execute(
                    f"SELECT conversation_id FROM {_cl.LEDGER_TABLE} WHERE block_id IN "
                    f"({','.join('?' * len(ids))})", ids)} if ids else ():
                _cl.mark_extraction_state(conn, cid)    # partial, not extracted
            conn.commit()
            print(f"  Quarantined {n} pending or failed chunk(s). They are not retried; "
                  f"`baselayer run` needs --accept-gaps to author over them.")
        if args.action == "ack-model":
            items = _cl.model_backlog(conn, configured)
            chosen = []
            if args.all:
                chosen = items
            else:
                for p in args.block_ids:
                    hits = [i for i in items if i["block_id"].startswith(p)]
                    if len(hits) != 1:
                        print(f"Error: block id '{p}' matches {len(hits)} backlog item(s).")
                        sys.exit(1)
                    chosen += hits
                if args.conv_id:
                    chosen += [i for i in items if i["conversation_id"] == args.conv_id]
            if not chosen and not (args.all or args.block_ids or args.conv_id):
                print("Error: name block ids, --conv-id or --all.")
                sys.exit(1)
            n = _cl.ack_model(conn, chosen, configured, note=args.note)
            conn.commit()
            print(f"  Acknowledged {n} backlog item(s) against the configured model "
                  f"{configured}. Nothing was re-run; re-extracting them is a separate, "
                  f"deliberate action.")


def _mcp_add_hint():
    """The MCP registration command to print after a build. With the default data root the server is
    registered for every folder (user scope); with MEMORY_SYSTEM_ROOT set (a build for someone
    else, or a separate corpus) it is registered for the current project only and told the root."""
    root = os.environ.get("MEMORY_SYSTEM_ROOT")
    if root:
        root = str(Path(root).resolve())
        return ('claude mcp add --scope local -e "MEMORY_SYSTEM_ROOT=%s" '
                "--transport stdio base-layer -- baselayer-mcp" % root)
    return "claude mcp add --scope user --transport stdio base-layer -- baselayer-mcp"


def _check_api_key():
    """Check that ANTHROPIC_API_KEY is set."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Error: ANTHROPIC_API_KEY environment variable not set.")
        print("Get a key at https://console.anthropic.com/, then set the ANTHROPIC_API_KEY")
        print("environment variable (shell profile or secrets manager) and open a new shell.")
        sys.exit(1)


def _check_extraction_complete():
    """S98 gate: Block author/compose if no facts have been extracted.

    Simple check: are there extracted facts in the database? If zero facts,
    extraction hasn't run. Works correctly for both conversation mode (multi-message)
    and document mode (1-message-per-file).
    """
    from baselayer.config import DATABASE_FILE
    if not DATABASE_FILE.exists():
        return

    import sqlite3
    conn = sqlite3.connect(str(DATABASE_FILE))
    try:
        total_convs = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        fact_count = conn.execute("SELECT COUNT(*) FROM memory_facts WHERE superseded_by IS NULL").fetchone()[0]
        extracted = conn.execute("SELECT COUNT(*) FROM extraction_log").fetchone()[0]
    except Exception:
        conn.close()
        return

    conn.close()

    if total_convs == 0:
        print("Error: No conversations imported. Run 'baselayer import' first.")
        sys.exit(1)

    if fact_count == 0 and extracted == 0:
        print(f"Error: No facts extracted from {total_convs} conversations.")
        print(f"Run extraction before authoring.")
        print(f"To force anyway: set BASELAYER_SKIP_EXTRACTION_GATE=1")
        if not os.environ.get("BASELAYER_SKIP_EXTRACTION_GATE"):
            sys.exit(1)
        else:
            print(f"  WARNING: Proceeding with zero facts (gate overridden).")


def _check_fact_floor():
    """S98 Phase 3A: Block author/compose if fact quality is insufficient.

    Multi-dimensional check:
    - Identity-tier facts >= 50
    - Distinct predicates >= 15
    - Source documents >= 5

    2026-05-19: The identity-fact count used to filter on
    `fact_type IN ('behavioral','positional')`. fact_type is the pre-D-056
    classification taxonomy; D-056 Tier 2 replaced it with the structured
    predicate taxonomy and nothing populates fact_type on new extractions. The
    filter made the gate read near-zero on every fresh structured corpus.
    knowledge_tier='identity' (assigned from IDENTITY_PREDICATES, which encode
    the behavioral/positional predicates the old filter intended) is the
    correct post-D-056 signal.
    """
    from baselayer.config import DATABASE_FILE
    if not DATABASE_FILE.exists():
        return

    import sqlite3
    conn = sqlite3.connect(str(DATABASE_FILE))
    try:
        # Identity-tier facts (knowledge_tier is the post-D-056 identity signal)
        identity_facts = conn.execute("""
            SELECT COUNT(*) FROM memory_facts
            WHERE superseded_by IS NULL
              AND knowledge_tier = 'identity'
        """).fetchone()[0]

        # Distinct predicates
        distinct_preds = conn.execute("""
            SELECT COUNT(DISTINCT predicate) FROM memory_facts
            WHERE superseded_by IS NULL AND predicate IS NOT NULL
        """).fetchone()[0]

        # Source documents
        source_docs = conn.execute("""
            SELECT COUNT(DISTINCT source_conversation_id) FROM memory_facts
            WHERE superseded_by IS NULL
        """).fetchone()[0]
    except Exception:
        conn.close()
        return
    conn.close()

    failures = []
    if identity_facts < 50:
        failures.append(f"identity-tier facts: {identity_facts}/50")
    if distinct_preds < 15:
        failures.append(f"distinct predicates: {distinct_preds}/15")
    if source_docs < 5:
        failures.append(f"source documents: {source_docs}/5")

    if failures:
        print(f"Error: Fact quality below threshold: {', '.join(failures)}.")
        print(f"Extract more data or check extraction quality.")
        print(f"To force anyway: set BASELAYER_SKIP_FACT_FLOOR=1")
        if not os.environ.get("BASELAYER_SKIP_FACT_FLOOR"):
            sys.exit(1)
        else:
            print(f"  WARNING: Proceeding despite low fact quality (gate overridden).")


def _check_pipeline_lock():
    """S98 Phase 3A: Prevent concurrent pipeline runs (max 2).

    Uses a simple lock file with PID. Checks if PID is still alive.
    """
    from baselayer.config import PROJECT_ROOT
    lock_file = PROJECT_ROOT / "data" / ".pipeline.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)

    current_pid = os.getpid()

    if lock_file.exists():
        try:
            content = lock_file.read_text().strip()
            pids = [int(p) for p in content.split("\n") if p.strip()]
            # Check which PIDs are still alive
            alive = []
            for pid in pids:
                try:
                    os.kill(pid, 0)  # Signal 0 = check if alive (Unix)
                    alive.append(pid)
                except (OSError, ProcessLookupError, SystemError, PermissionError):
                    pass  # Process dead or Windows incompatibility

            if len(alive) >= 2:
                print(f"Error: {len(alive)} pipelines already running (max 2). PIDs: {alive}")
                print(f"Wait for one to finish or kill a process.")
                sys.exit(1)

            # Add our PID
            alive.append(current_pid)
            lock_file.write_text("\n".join(str(p) for p in alive))
        except (ValueError, IOError):
            # Corrupted lock file; overwrite
            lock_file.write_text(str(current_pid))
    else:
        lock_file.write_text(str(current_pid))

    # Register cleanup on exit
    import atexit
    def _cleanup_lock():
        try:
            if lock_file.exists():
                content = lock_file.read_text().strip()
                pids = [p for p in content.split("\n") if p.strip() and int(p) != current_pid]
                if pids:
                    lock_file.write_text("\n".join(pids))
                else:
                    lock_file.unlink(missing_ok=True)
        except Exception:
            pass
    atexit.register(_cleanup_lock)


def _snapshot_before_clear(memory_dir=None):
    """S98 Phase 3A: Snapshot current state before V2 clear.

    Copies memory.db + ChromaDB vectors to .snapshot/ directory.
    Returns snapshot path for potential restore.
    """
    from baselayer.config import DATABASE_FILE, VECTORS_DIR, PROJECT_ROOT
    import shutil
    from datetime import datetime

    base = Path(memory_dir) if memory_dir else PROJECT_ROOT
    db_path = base / "data" / "database" / "memory.db"
    vectors_path = base / "data" / "vectors"
    snapshot_dir = base / "data" / ".snapshot" / datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    if db_path.exists():
        shutil.copy2(str(db_path), str(snapshot_dir / "memory.db"))
        print(f"  Snapshot: database -> {snapshot_dir / 'memory.db'}")

    if vectors_path.exists():
        shutil.copytree(str(vectors_path), str(snapshot_dir / "vectors"))
        print(f"  Snapshot: vectors -> {snapshot_dir / 'vectors'}")

    print(f"  Snapshot saved: {snapshot_dir}")
    return snapshot_dir


def _check_manifest(subject_id, source_dir):
    """S98 Phase 3B: Block pipeline if source fingerprint unchanged since last run."""
    from baselayer.config import DATABASE_FILE, compute_source_fingerprint
    if not DATABASE_FILE.exists() or not source_dir:
        return

    import sqlite3
    fingerprint = compute_source_fingerprint(source_dir)
    if not fingerprint:
        return

    conn = sqlite3.connect(str(DATABASE_FILE))
    try:
        row = conn.execute(
            "SELECT source_fingerprint FROM subjects WHERE id = ?", (subject_id,)
        ).fetchone()
    except Exception:
        conn.close()
        return
    conn.close()

    if row and row[0] == fingerprint:
        print(f"Error: Source data unchanged since last pipeline run (fingerprint: {fingerprint[:12]}...).")
        print(f"Scrape new content before re-running, or set BASELAYER_SKIP_MANIFEST_GATE=1")
        if not os.environ.get("BASELAYER_SKIP_MANIFEST_GATE"):
            sys.exit(1)
        else:
            print(f"  WARNING: Proceeding despite unchanged source (gate overridden).")


def _update_manifest(subject_id, source_dir):
    """Store current source fingerprint in subjects table after successful run."""
    from baselayer.config import DATABASE_FILE, compute_source_fingerprint
    if not DATABASE_FILE.exists() or not source_dir:
        return

    import sqlite3
    fingerprint = compute_source_fingerprint(source_dir)
    if not fingerprint:
        return

    conn = sqlite3.connect(str(DATABASE_FILE))
    try:
        conn.execute(
            "UPDATE subjects SET source_fingerprint = ?, updated_at = datetime('now') WHERE id = ?",
            (fingerprint, subject_id)
        )
        conn.commit()
    except Exception:
        pass
    conn.close()


def cmd_subject(args):
    """S98 Phase 3B: Subject registry commands."""
    from baselayer.config import DATABASE_FILE
    import sqlite3

    if not DATABASE_FILE.exists():
        print("Error: No database. Run 'baselayer init' first.")
        sys.exit(1)

    conn = sqlite3.connect(str(DATABASE_FILE))
    conn.row_factory = sqlite3.Row

    if args.subject_action == "list":
        rows = conn.execute("""
            SELECT id, name, status, version, wave, tier, fact_count, sent
            FROM subjects ORDER BY wave, name
        """).fetchall()

        if not rows:
            print("No subjects in registry. Run migration script first.")
            conn.close()
            return

        print(f"\n{'ID':25s} {'Name':25s} {'Status':15s} {'Ver':4s} {'Wave':5s} {'Facts':>6s} {'Sent':>5s}")
        print("-" * 90)
        for r in rows:
            wave = str(r["wave"]) if r["wave"] else "-"
            sent = "Y" if r["sent"] else ""
            facts = str(r["fact_count"]) if r["fact_count"] else "-"
            print(f"{r['id']:25s} {r['name']:25s} {r['status']:15s} {r['version'] or 'V1':4s} {wave:5s} {facts:>6s} {sent:>5s}")
        print(f"\nTotal: {len(rows)} subjects")

    elif args.subject_action == "show":
        if not args.subject_id:
            print("Error: --id required for 'show'")
            sys.exit(1)
        row = conn.execute("SELECT * FROM subjects WHERE id = ?", (args.subject_id,)).fetchone()
        if not row:
            print(f"Subject '{args.subject_id}' not found")
            sys.exit(1)
        for key in row.keys():
            print(f"  {key:25s}: {row[key]}")

    conn.close()


def cmd_batch_extract(args):
    """Batch re-extraction via Anthropic Batch API."""
    _check_api_key()
    import baselayer.batch_extract as batch_extract

    if args.submit:
        batch_extract.run_submit(
            skip_extracted=bool(getattr(args, "incremental", False)),
            turn_contract=True if getattr(args, "turn_contract", False) else None)
    elif args.status:
        batch_extract.run_status()
    elif args.process:
        # 2026-05-18: --resume skips Phase 1 (reset of facts + ChromaDB).
        # Use for follow-up batches that augment an existing v2 set rather than
        # replace it (e.g. retry of failed chunks from a prior batch).
        batch_extract.run_process(resume=getattr(args, "resume", False))
    else:
        print("Specify --submit, --status, or --process")
        print("  --submit   Build prompts and submit batch")
        print("  --status   Check processing status")
        print("  --process  Process completed results")
        print("  --process --resume  Process results without resetting existing facts")


def cmd_rebuild_fts(args):
    """Rebuild the FTS5 full-text search index from existing facts."""
    import sqlite3
    from baselayer.config import DATABASE_FILE, get_db

    if not DATABASE_FILE.exists():
        print("No database found. Run: baselayer init")
        sys.exit(1)

    with contextlib.closing(get_db()) as conn:
        # Check if FTS5 table exists
        fts_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='memory_facts_fts'"
        ).fetchone()

        if not fts_exists:
            # Create FTS5 table and triggers
            print("  Creating FTS5 virtual table...")
            try:
                conn.executescript("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_facts_fts USING fts5(
                        fact_text,
                        content='memory_facts',
                        content_rowid='rowid'
                    );

                    CREATE TRIGGER IF NOT EXISTS memory_facts_ai AFTER INSERT ON memory_facts BEGIN
                        INSERT INTO memory_facts_fts(rowid, fact_text) VALUES (new.rowid, new.fact_text);
                    END;

                    CREATE TRIGGER IF NOT EXISTS memory_facts_ad AFTER DELETE ON memory_facts BEGIN
                        INSERT INTO memory_facts_fts(memory_facts_fts, rowid, fact_text) VALUES('delete', old.rowid, old.fact_text);
                    END;

                    CREATE TRIGGER IF NOT EXISTS memory_facts_au AFTER UPDATE ON memory_facts BEGIN
                        INSERT INTO memory_facts_fts(memory_facts_fts, rowid, fact_text) VALUES('delete', old.rowid, old.fact_text);
                        INSERT INTO memory_facts_fts(rowid, fact_text) VALUES (new.rowid, new.fact_text);
                    END;
                """)
            except sqlite3.OperationalError as e:
                print(f"  Error: FTS5 not available in this SQLite build: {e}")
                print("  FTS5 is included in most SQLite distributions since 3.9.0.")
                sys.exit(1)

        # Rebuild the index from existing data
        print("  Rebuilding FTS5 index from existing facts...")
        conn.execute("INSERT INTO memory_facts_fts(memory_facts_fts) VALUES('rebuild')")
        conn.commit()

        # Verify
        fts_count = conn.execute("SELECT COUNT(*) FROM memory_facts_fts").fetchone()[0]
        fact_count = conn.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0]

        print(f"\n  FTS5 index rebuilt successfully.")
        print(f"  Indexed {fts_count} facts (total in DB: {fact_count})")
        print(f"  The search_facts MCP tool will now use FTS5 for faster lookups.")


def _add_rate_args(p):
    from baselayer.distillation import spend as _spend
    _spend.add_rate_args(p)
    _spend.add_spend_args(p)


def main():
    # Force UTF-8 stdout/stderr on Windows to prevent UnicodeEncodeError (cp1252)
    import sys as _sys
    if _sys.stdout.encoding and _sys.stdout.encoding.lower() != 'utf-8':
        import io
        _sys.stdout = io.TextIOWrapper(_sys.stdout.buffer, encoding='utf-8', errors='replace')
        _sys.stderr = io.TextIOWrapper(_sys.stderr.buffer, encoding='utf-8', errors='replace')

    parser = argparse.ArgumentParser(
        prog="baselayer",
        description="Base Layer - Personal AI Memory System",
        epilog="Learn more: https://github.com/agulaya24/BaseLayer",
    )
    from baselayer import __version__
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # init
    p_init = subparsers.add_parser("init", help="Initialize a fresh database")
    # THIS FLAG DOES NOT DELETE ANYTHING AND THE OLD HELP SAID IT DID.
    # init_database.py is CREATE TABLE IF NOT EXISTS throughout: zero DROP, zero DELETE.
    # A user reaching for --force wants a clean rebuild; what they get is a no-op, and the
    # re-extraction behind it then reports "all already done", which reads as success. A real
    # reset is `python -m baselayer.extract_facts --reset`, which deletes extracted facts, the
    # extraction log and the memory_facts vector collection. `forget --all` plus deleting
    # data/vectors/ is NOT a reset: forget only hides facts and leaves extraction_log intact,
    # so the next extract reports "all already done" and processes nothing (reproduced
    # 2026-09-27 on a scratch corpus).
    p_init.add_argument("--force", action="store_true",
                        help="Re-run initialization. NOT destructive: no tables are dropped and "
                             "no rows deleted. For a clean re-extraction use "
                             "`python -m baselayer.extract_facts --reset` (irreversible), or "
                             "point MEMORY_SYSTEM_ROOT at an empty directory.")
    p_init.add_argument("--accept-data-processing", action="store_true",
                        help="Non-interactive acknowledgement of the privacy notice "
                             "(conversation text is sent to the Anthropic API during "
                             "extraction). Recorded in entity_map.json. Without this "
                             "flag, init prompts and exits non-zero if it cannot.")
    p_init.add_argument("--name", type=str, default=None,
                        help="Name the system should use for you (skips the prompt)")
    p_init.add_argument("--pronouns", type=str, default=None,
                        help='Pronouns for the specification layers, e.g. "they/them" '
                             "(skips the prompt)")
    p_init.set_defaults(func=cmd_init)

    # import
    p_import = subparsers.add_parser("import", help="Import conversation history or text files")
    p_import.add_argument("file", help="Path to export file (.zip, .json) or text file/directory")
    p_import.add_argument("--source", choices=["chatgpt", "claude_web", "claude_code", "journal", "text",
                                               "history", "meetings"],
                          help="Source type (auto-detected if omitted)")
    p_import.set_defaults(func=cmd_import)

    # estimate
    p_estimate = subparsers.add_parser("estimate", help="Estimate extraction cost from the dated rate table (a floor; authoring is not priced)")
    p_estimate.set_defaults(func=cmd_estimate)

    # extract
    p_extract = subparsers.add_parser("extract", help="Extract facts from conversations")
    p_extract.add_argument("--limit", type=int, help="Max conversations to process")
    p_extract.add_argument("--backend", choices=["ollama", "anthropic"],
                           help="LLM backend (default: anthropic)")
    p_extract.add_argument("--identity-only", action="store_true",
                           help="Extract only identity-relevant facts from project conversations (D-048)")
    p_extract.add_argument("--source", choices=["chatgpt", "claude_code", "claude_code_db_copy",
                                                "claude_desktop_agent", "claude_code_history",
                                                "claude_web", "meeting", "journal", "text_file"],
                           help="Filter to a specific stored conversation source. 'claude_code' "
                                "selects every source with Claude Code session shape "
                                "(claude_code, claude_code_db_copy, claude_desktop_agent); name "
                                "one of those to select it alone")
    p_extract.add_argument("--retry-errors", action="store_true",
                           help="Also extract the conversations whose extraction failed on an "
                                "earlier run (a plain rerun skips them)")
    p_extract.add_argument("--document-mode", action="store_true",
                           help="Document extraction mode (papers, books, patents)")
    p_extract.add_argument("--turn-contract", action="store_true",
                           help="Turn-contract extraction: only the subject's own turns are "
                                "citable and every fact is gated on verbatim evidence spans "
                                "(docs/core/TURN_CONTRACT.md). Needs a fresh corpus directory. "
                                "Every chunk is a checkpoint in the chunk ledger: a rerun calls "
                                "only chunks that are not done, and the command exits 1 while "
                                "any chunk is pending or failed (`baselayer chunks list`).")
    p_extract.set_defaults(func=cmd_extract)

    # embed
    p_embed = subparsers.add_parser("embed", help="Embed imported messages for `baselayer search` "
                                    "(fact vectors are written during extraction)")
    p_embed.set_defaults(func=cmd_embed)

    # author
    p_author = subparsers.add_parser("author", help="Generate the three specification layers (Sonnet API)")
    p_author.add_argument("--layer", choices=["anchors", "core", "predictions", "all"],
                          help="Which layer to generate (default: all)")
    p_author.add_argument("--no-citations", action="store_true",
                          help="Disable Citations API (use self-citation fallback)")
    p_author.add_argument("--compose", action="store_true",
                          help="OPTIONAL: also compose the unified brief after the layers "
                               "(off by default)")
    p_author.set_defaults(func=cmd_author)

    # compose (S62: unified brief from deployed layers). Optional and separate: not part of
    # `run` or `author-from-package` by default.
    p_compose = subparsers.add_parser("compose",
        help="OPTIONAL, legacy: compose a unified prose brief from the deployed layers (Opus "
             "API). Not run by `baselayer run`; the three layers are the specification.")
    p_compose.set_defaults(func=cmd_compose)

    # --- interpretive distillation (EXPERIMENTAL) ---------------------------------
    # Successor authoring path. `author` above stays the shipped default; removing it
    # is a separate decision. Test coverage on this path is mutation tests over distill.py's
    # citation audit and ledger metrics plus call-shape tests of author_from_package's
    # request, plus end-to-end runs against fake clients. distill_batch.py (module-only,
    # not exposed here) strips like distill.py; convergence.py (script-only) does not.
    p_distill = subparsers.add_parser("distill",
        help="EXPERIMENTAL: distill every fact into an auditable tree, one run per "
             "layer. Successor to `author`; coverage is mutation tests over the "
             "citation audit, most measurements from one small corpus.")
    p_distill.add_argument("--db", default=None,
                           help="SQLite corpus (default: this project's memory.db), opened read-only")
    p_distill.add_argument("--out", required=True,
                           help="where to write the tree JSON. Its directory must already exist "
                                "(checked before any model call); the tree is written after the "
                                "last leaf.")
    p_distill.add_argument("--model", default="claude-sonnet-5")
    p_distill.add_argument("--max-facts", type=int, default=120, help="chunk size (untuned lever: "
                           "finer chunks cite more facts and cost proportionally more)")
    p_distill.add_argument("--limit-chunks", type=int, default=0,
                           help="stop after N chunks (stamped PARTIAL_RUN)")
    p_distill.add_argument("--partition", default="predicate",
                           choices=["predicate", "category", "predcat", "random", "semantic", "time"],
                           help="chunking strategy; `semantic` additionally needs scikit-learn "
                                "(pip install scikit-learn)")
    p_distill.add_argument("--seed", type=int, default=0)
    p_distill.add_argument("--layer", default=None,
                           choices=["anchors", "blind", "core", "predictions"],
                           help="layer directive: anchors, core or predictions. Default when "
                                "omitted: `blind`, the undirected control arm, whose tree is not a "
                                "layer; a warning is printed. Always pass it.")
    p_distill.add_argument("--checkpoint", default="", help="write leaves here after every chunk")
    p_distill.add_argument("--resume-from", default="", help="reload leaves from a checkpoint file")
    p_distill.add_argument("--write-provenance", action="store_true",
                           help="persist root citations to layer_claim_provenance. WRITES to "
                                "the corpus db; off by default.")
    _add_rate_args(p_distill)
    p_distill.add_argument("--include-other-subjects", action="store_true",
                           help="admit facts whose subject is not the person, labelled as "
                                "context about someone else (excluded by default, counted "
                                "either way)")
    p_distill.add_argument("--exclude-ids", default=None, metavar="FILE",
                           help="leave these fact ids out of the distillation population (JSON "
                                "list or one id per line; full uuid or 8-char prefix). The file's "
                                "sha256 and counts are stamped into the tree.")
    p_distill.set_defaults(func=cmd_distill)

    p_assemble = subparsers.add_parser("assemble",
        help="EXPERIMENTAL: stratify distillation trees into one handoff package per "
             "layer (no API calls).")
    p_assemble.add_argument("trees", nargs="+", help="tree JSONs from `baselayer distill`, same layer")
    p_assemble.add_argument("--out", required=True, help="where to write the package JSON")
    p_assemble.add_argument("--min-runs", type=int, default=None,
                            help="runs a singularity must appear in to count as verified "
                                 "(default: a strict majority of the trees given, n // 2 + 1; "
                                 "with one tree the verified label is withheld)")
    p_assemble.add_argument("--shard-token-budget", type=int, default=None,
                            help="tokens of rendered evidence one author request may carry "
                                 "(default BASELAYER_LEAF_PAYLOAD_CEILING or 400000); over it "
                                 "the package is split into shards and --out is a manifest")
    p_assemble.set_defaults(func=cmd_assemble)

    p_afp = subparsers.add_parser("author-from-package",
        help="EXPERIMENTAL: author layers from handoff packages (the unified brief only "
             "with --compose); every claim "
             "must cite fact ids (strict schema). Tests run it end to end against a "
             "scripted fake client; no test calls the API. "
             "Successor to `author`, which remains the shipped path.")
    _add_rate_args(p_afp)
    p_afp.add_argument("--package", action="append", required=True,
                       help="handoff package json; repeat once per layer")
    p_afp.add_argument("--outdir", required=True)
    p_afp.add_argument("--model", default="claude-opus-5",
                       help="authoring+compose. Compose is 0.24%% of pipeline cost, so the "
                            "best model here is effectively free.")
    p_afp.add_argument("--effort", default="high",
                       choices=["low", "medium", "high", "xhigh", "max"],
                       help="output_config.effort (default high; Opus 5.5 would otherwise "
                            "default to medium)")
    p_afp.add_argument("--max-tokens", type=int, default=None,
                       help="per-call ceiling for layers; compose gets 1.5x. Thinking counts "
                            "toward it.")
    p_afp.add_argument("--compose", action="store_true",
                       help="OPTIONAL, off by default: also compose the unified brief from "
                            "the authored layers")
    p_afp.add_argument("--db", default=None,
                       help="the corpus memory.db the packages were built from, read-only, "
                            "for the coverage gaps manifest written beside the layers "
                            "(coverage_gaps_<id>.json); without it the manifest says the chunk "
                            "ledger was not checked")
    p_afp.set_defaults(func=cmd_author_from_package)

    p_vspec = subparsers.add_parser("verify-spec",
        help="Verify an authored specification against its corpus: citations, voice, "
             "duplicates, triggers (deterministic) and, with --run-model, model-judged "
             "support, voice, fidelity, cross-claim relations and contradiction reads. "
             "Read-only on the corpus; writes only --out. Default is a priced dry run.")
    from baselayer.verification.run import build_parser as _vspec_parser
    _vspec_parser(p_vspec)
    p_vspec.set_defaults(func=cmd_verify_spec)

    p_cons = subparsers.add_parser("consolidate",
        help="Consolidate an authored specification into what an agent is served: always-on "
             "claims in full plus trigger categories whose lines name the claim ids to pull, "
             "and an index JSON for the pull tool. Mechanical stages, no model call; reads the "
             "spec dir, writes only --out.")
    from baselayer.consolidation.run import build_parser as _cons_parser
    _cons_parser(p_cons)
    p_cons.set_defaults(func=cmd_consolidate)


    # brief
    p_brief = subparsers.add_parser("brief",
        help="[ARCHIVED] Assemble a context-retrieval brief via assemble_brief.py; "
             "the optional prose brief now comes from 'compose' or author-from-package --compose")
    p_brief.add_argument("message", help="The message to build the brief for")
    p_brief.set_defaults(func=cmd_brief)

    # chat
    p_chat = subparsers.add_parser("chat",
        help="[ARCHIVED] Interactive memory-augmented chat via assemble_brief.py; "
             "kept for compatibility, not part of either build path")
    p_chat.set_defaults(func=cmd_chat)

    # serve (0.3.0 toggle for MCP spec serving)
    p_serve = subparsers.add_parser(
        "serve",
        help="Toggle MCP spec serving on/off without restarting Claude Code",
    )
    p_serve.add_argument(
        "action",
        choices=["enable", "disable", "status"],
        help="enable/disable spec serving, or print current status",
    )
    p_serve.set_defaults(func=cmd_serve)

    # log (post-0.3.0: inspect MCP call traces per Claude Code session)
    p_log = subparsers.add_parser(
        "log",
        help="Inspect MCP call logs (per-session call traces with reasons)",
    )
    p_log.add_argument(
        "action",
        choices=["list", "show", "tail", "stats"],
        help="list: all sessions; show: full log for a session; tail: last N calls; stats: aggregate",
    )
    p_log.add_argument("--pid", type=int, default=None,
                       help="Session PID for show/tail (default: most recent active)")
    p_log.add_argument("--limit", type=int, default=20,
                       help="Number of recent calls for tail (default: 20)")
    p_log.set_defaults(func=cmd_log)

    # subject (S98 Phase 3B)
    p_subject = subparsers.add_parser("subject", help="Subject registry (list/show)")
    p_subject.add_argument("subject_action", choices=["list", "show"], help="Action")
    p_subject.add_argument("--id", dest="subject_id", help="Subject ID (for show)")
    p_subject.set_defaults(func=cmd_subject)

    # stats
    p_stats = subparsers.add_parser("stats", help="Show database statistics")
    p_stats.set_defaults(func=cmd_stats)

    # search
    p_search = subparsers.add_parser("search", help="Search facts")
    p_search.add_argument("query", help="Search query")
    p_search.set_defaults(func=cmd_search)

    # forget
    p_forget = subparsers.add_parser(
        "forget",
        help="Hide facts (soft delete, by ID, conversation, or all). Raw conversation text "
             "stays; specification layers already written are not regenerated (they are "
             "marked stale).",
        description="Hide facts by marking them superseded and removing their vectors. "
                    "This is a soft delete: the fact rows stay in the database and can be "
                    "restored; the removed vectors are not. Raw conversation text is not "
                    "removed: the imported messages the facts came from stay in the database. "
                    "Specification layers already written are not regenerated, so a served "
                    "specification can still carry claims built from hidden facts until you "
                    "re-author them (`baselayer author`; `--compose` only rebuilds the optional "
                    "brief). After a forget they are marked stale, "
                    "and `baselayer stats` and the MCP server say so. To remove everything, "
                    "delete the data directory and the MCP session logs under "
                    "~/.baselayer/sessions/, which record tool queries.")
    p_forget.add_argument("--fact", type=str, metavar="ID",
                          help="Hide a specific fact by its ID")
    p_forget.add_argument("--conversation", type=str, metavar="ID",
                          help="Hide all facts extracted from a conversation ID (its raw text stays)")
    p_forget.add_argument("--all", action="store_true",
                          help="Hide ALL active facts (requires confirmation). Not a reset: "
                               "re-extraction still skips conversations already processed.")
    p_forget.set_defaults(func=cmd_forget)

    # provenance (S56: trace layer claims to source facts)
    p_prov = subparsers.add_parser("provenance", help="Trace specification claims to supporting facts")
    p_prov.add_argument("--claim", type=str, metavar="ID",
                         help="Trace a specific claim by lexicon ID (e.g. A1, P3, C2)")
    p_prov.set_defaults(func=cmd_provenance)

    # verify (S57: vector + claim verification)
    p_verify = subparsers.add_parser("verify",
        help="Verify specification layer provenance (vector similarity + claim checks)")
    p_verify.add_argument("--layer", choices=["anchors", "core", "predictions", "all"],
                           default="all", help="Which layer to verify (default: all)")
    verify_mode = p_verify.add_mutually_exclusive_group()
    verify_mode.add_argument("--vector", action="store_true",
                              help="Run vector verification only (skip claim checks)")
    verify_mode.add_argument("--claims", action="store_true",
                              help="Run claim verification only (skip vector audit)")
    verify_mode.add_argument("--nli", action="store_true",
                              help="Run NLI entailment verification (DeBERTa, local, ~400ms/pair)")
    verify_mode.add_argument("--generate", action="store_true",
                              help="Generate vector provenance from scratch (for layers missing citation provenance)")
    p_verify.add_argument("--claim", type=str, metavar="ID",
                           help="Verify a specific claim (e.g. A1, P3, C2)")
    p_verify.set_defaults(func=cmd_verify)

    # review
    p_review = subparsers.add_parser("review", help="Review and correct facts interactively")
    p_review.add_argument("--tier", choices=["identity", "situational", "context"],
                          help="Filter by knowledge tier")
    p_review.add_argument("--limit", type=int, default=50,
                          help="Max facts to review (default: 50)")
    p_review.set_defaults(func=cmd_review)

    # journal
    p_journal = subparsers.add_parser("journal", help="Guided journal prompts for building a behavioral specification")
    p_journal.set_defaults(func=cmd_journal)

    # checkpoint (Session 49 -- quality gates; scoring/classification stages archived in S79)
    p_checkpoint = subparsers.add_parser("checkpoint",
        help="Pipeline quality checkpoints (extraction/all)")
    p_checkpoint.add_argument("stage", choices=["extraction", "scoring", "classification", "all"],
                              help="Which checkpoint to run (scoring/classification are legacy stages from pre-S79 pipeline)")
    p_checkpoint.set_defaults(func=cmd_checkpoint)

    # batch-extract (Session 50 -- Anthropic Batch API re-extraction)
    p_batch = subparsers.add_parser("batch-extract",
        help="Batch re-extraction via Anthropic Batch API (50%% cost)")
    p_batch.add_argument("--submit", action="store_true",
                         help="Build prompts and submit batch to Anthropic API")
    p_batch.add_argument("--status", action="store_true",
                         help="Check batch processing status")
    p_batch.add_argument("--process", action="store_true",
                         help="Process completed batch results into database")
    p_batch.add_argument("--resume", action="store_true",
                         help="With --process: skip Phase 1 reset; augment "
                              "existing facts instead of replacing them. Use "
                              "for follow-up retry batches. Turn mode: stores only "
                              "results not yet consumed and retries, synchronously, "
                              "the chunks this batch recorded as failed in the "
                              "chunk ledger.")
    p_batch.add_argument("--turn-contract", action="store_true",
                         help="With --submit: turn-contract requests (gated at --process). "
                              "Needs a fresh corpus directory.")
    p_batch.add_argument("--incremental", action="store_true",
                         help="With --submit: only conversations not yet extracted, plus "
                              "sessions that grew since their extraction (turn mode). "
                              "Process with --process --resume; a bare --process refuses it.")
    p_batch.set_defaults(func=cmd_batch_extract)

    # chunks: the chunk ledger of a turn-contract extraction
    p_chunks = subparsers.add_parser("chunks",
        help="The chunk ledger of a turn-contract extraction: list chunks by status, "
             "requeue failed or quarantined ones, quarantine one, list and acknowledge the "
             "model backlog, list the review backlog")
    chunks_sub = p_chunks.add_subparsers(dest="action", required=True)
    c_list = chunks_sub.add_parser("list", help="List chunks and the count per status")
    c_list.add_argument("--status", choices=["pending", "done", "failed", "quarantined",
                                             "split", "open"],
                        help="Only this status (open = pending or failed)")
    c_list.add_argument("--conv-id", default=None, help="Only this conversation")
    c_list.add_argument("--limit", type=int, default=50, help="At most N rows (default 50)")
    c_list.add_argument("--backlog", action="store_true",
                        help="The model backlog: done work not extracted with the configured "
                             "model. Work with no recorded model takes it from its facts' "
                             "extraction_model stamps (mixed when they disagree, 'unknown' "
                             "when none carries one). Nothing re-runs it; see `chunks ack-model`")
    c_list.add_argument("--review", "--reviews", dest="review", action="store_true",
                        help="The review backlog: every quarantined chunk with why it failed "
                             "(truncated, unparseable, refusal, ...) and its error text, and "
                             "every request to re-extract an already extracted conversation "
                             "(--conversation / a pilot sample). Nothing acts on either")
    c_retry = chunks_sub.add_parser("retry",
        help="Requeue failed or quarantined chunks as pending with their attempts reset; "
             "the next extract runs them. Naming the legacy block of a migrated conversation "
             "re-extracts nothing: it is recorded for review (`chunks list --review`).")
    c_retry.add_argument("block_ids", nargs="*", help="Block ids (or unique prefixes)")
    c_retry.add_argument("--reason", default=None,
                         help="Why, recorded with a review request for a legacy block")
    c_retry.add_argument("--conv-id", default=None,
                         help="Every failed or quarantined chunk of this conversation")
    c_retry.add_argument("--all-quarantined", action="store_true",
                         help="Every quarantined chunk")
    c_quar = chunks_sub.add_parser("quarantine",
        help="Quarantine pending or failed chunks by hand: not retried; `baselayer run` "
             "then needs --accept-gaps")
    c_quar.add_argument("block_ids", nargs="+", help="Block ids (or unique prefixes)")
    c_quar.add_argument("--reason", required=True, help="Why (recorded in last_error)")
    c_ack = chunks_sub.add_parser("ack-model",
        help="Acknowledge model-backlog items (`chunks list --backlog`): records that they were "
             "seen against the configured model, with a timestamp. Re-runs nothing")
    c_ack.add_argument("block_ids", nargs="*", help="Block ids (or unique prefixes)")
    c_ack.add_argument("--conv-id", default=None, help="Every backlog item of this conversation")
    c_ack.add_argument("--all", action="store_true", help="Every backlog item")
    c_ack.add_argument("--note", default=None, help="Recorded with the acknowledgement")
    p_chunks.set_defaults(func=cmd_chunks)


    # rebuild-fts (Session 57, C11: FTS5 full-text search index)
    p_fts = subparsers.add_parser("rebuild-fts",
        help="Rebuild FTS5 full-text search index from existing facts")
    p_fts.set_defaults(func=cmd_rebuild_fts)

    # ui (Session 72: local drag-and-drop web UI)
    p_ui = subparsers.add_parser("ui",
        help="Launch local web UI for drag-and-drop pipeline")
    p_ui.add_argument("--port", type=int, default=3141, help="Port (default: 3141)")
    p_ui.add_argument("--no-browser", action="store_true", help="Don't auto-open browser")
    #  resolved to a top-level module that does not exist, so
    #  died with ModuleNotFoundError on every invocation and all of ui.py was
    # unreachable. The module is baselayer.ui. Found by running all 25 subcommands; nothing
    # imports this lambda, so no test and no reader ever exercised it.
    def _launch_ui(args):
        from baselayer import ui
        return ui.main()

    p_ui.set_defaults(func=_launch_ui)

    # pipeline (S98 Phase 4: unified command with gates)
    p_pipeline = subparsers.add_parser("pipeline",
        help="Multi-subject pipeline for a subject already in the registry. Needs a "
             "subject_id, not a file. For your own export, use `run`.")
    p_pipeline.add_argument("subject_id", help="Subject ID from registry (e.g., my_subject)")
    p_pipeline.add_argument("--v2", action="store_true",
        help="V2 mode: snapshot, clear, re-extract with expanded corpus")
    p_pipeline.add_argument("--yes", "-y", action="store_true",
        help="Skip confirmation prompts")
    p_pipeline.add_argument("--reauthor", action="store_true",
        help="Regenerate the specification even when the source adds nothing new")
    p_pipeline.set_defaults(func=cmd_pipeline)

    # run: THE ENTRY POINT FOR A NEW USER, and NOT legacy.
    #
    # This comment previously read "legacy - kept for backward compat, use 'pipeline' for new
    # work". That is backwards for anyone outside this project. `pipeline` takes a subject_id
    # that must already exist in the registry; `run` takes a FILE. Someone arriving with a
    # ChatGPT export has no registry entry, so `run` is the only command they can use, and it
    # is what all six documents and the README correctly teach.
    #
    # The two are not versions of each other: `pipeline` is the internal multi-subject driver,
    # `run` is the single-corpus entry point. Neither replaces the other.
    p_run = subparsers.add_parser("run",
        help="One-command pipeline from a FILE: import > extract > author (the unified "
             "brief is optional and separate: `baselayer compose`). "
             "Start here if you have an export to process.")
    p_run.add_argument("file", help="Path to export file (.zip, .json) or text file/directory")
    p_run.add_argument("--source", choices=["chatgpt", "claude_web", "claude_code", "journal", "text"],
                        help="Source type (auto-detected if omitted)")
    p_run.add_argument("--yes", "-y", action="store_true",
                        help="Skip confirmation prompts")
    p_run.add_argument("--document-mode", action="store_true",
                        help="Use document extraction mode (for papers, books, patents)")
    p_run.add_argument("--subject", type=str,
                        help="Subject name for document mode tiering")
    p_run.add_argument("--reauthor", action="store_true",
                        help="Regenerate the specification even when the file adds nothing new. "
                             "Without it, a run that imports nothing new and has nothing waiting "
                             "for extraction stops before any API spend.")
    # Needed by sub-commands but not directly used
    p_run.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    p_run.add_argument("--limit", type=int, default=None, help=argparse.SUPPRESS)
    p_run.add_argument("--backend", default=None, help=argparse.SUPPRESS)
    p_run.add_argument("--identity-only", action="store_true", help=argparse.SUPPRESS)
    p_run.add_argument("--accept-data-processing", action="store_true",
                        help="Non-interactive acknowledgement of the privacy notice "
                             "for the init step (see `baselayer init --help`)")
    p_run.add_argument("--accept-gaps", action="store_true",
                        help="Author even though the chunk ledger holds quarantined chunks "
                             "(parts of the corpus no fact was extracted from). Without it "
                             "`run` stops before authoring. The gaps are stated in a manifest "
                             "beside the layers (coverage_gaps_<spec_run_id>.json), not in the "
                             "layer text; each layer's frontmatter points to it.")
    p_run.add_argument("--name", type=str, default=None, help=argparse.SUPPRESS)
    p_run.add_argument("--pronouns", type=str, default=None, help=argparse.SUPPRESS)
    p_run.set_defaults(func=cmd_run)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(0)

    args.func(args)


if __name__ == "__main__":
    main()
