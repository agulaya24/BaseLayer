# Changelog

All notable changes to Base Layer are documented here.

---

## Unreleased

Changes on `main` after 0.5.0. `pyproject.toml` still reports 0.5.0, and there is no 0.5.0 git tag; these entries move into a numbered, dated section when the next version is cut.

### Fact updates replace only a fact of the same kind
- When the duplicate check rules a new fact an UPDATE, it no longer replaces an older fact with a different predicate. The new fact is stored beside it, both stay live, and on the turn path the run record counts it as `audn_update_cross_predicate_as_add`.
- On the turn path an UPDATE stores the new fact's own checked wording. It used to store the duplicate-check model's rewrite, which had not passed the own-words check, beside the quotes of the original.
- On the legacy paths the model's merged wording is stored only when a live fact is replaced, so a fact deleted in `baselayer review` is not written back.
- Applies to new extraction only; facts already stored are unchanged.

### Turn-contract gate: subjects kept, modality strength flagged
- The gate no longer rewrites a subject to `user` because no span names it. Any subject that is not a configured name or generic form is kept; one no span names is counted in the run record as `subject_unnamed` (count and list), which replaces `subject_reassigned` and `subject_reassigned_from`. On a policy extraction of Zitkala-Ša's essays the old rule rewrote 9 of 31 subjects, replaced actions' names with `user`, and turned a guest into the host. Facts about another subject now stay out of the person's facts (distillation reads `subject = 'user'`).
- New strength check: a fact whose predicate asserts a modality (`obliges`, `prohibits`, `requires_consent_of` and the other policy modality predicates) stronger than its spans' own modal words carries a stretch label, `{"kind": "strength", "predicate", "stored", "span", "span_word"}`, in the new `memory_facts.stretch` column, counted as `strength_stretch`. The fact is not changed. The person vocabulary has no modality predicates, so person facts are never flagged.

### Extraction on Claude Haiku 5.5
- Turn-contract extraction (`--turn-contract`, sequential and batch; the cited build) now defaults to `claude-haiku-5-5` at effort medium (it was `claude-haiku-4-5-20251001`). In same-sample comparisons judged blind in both orders, against a same-model noise floor, it was preferred on essays, talks and mailing-list posts (31 / 1 / 8), weekly roundup posts (18 / 3 / 4) and chat (17 / 2 / 6), at 0.17 to 0.21 of the cost; effort high was no better than medium. `BASELAYER_LLM_EXTRACTION` sets the model on both paths, and `BASELAYER_EXTRACTION_EFFORT` the effort (empty sends none).
- Legacy extraction (`extract` without `--turn-contract`, and so `baselayer run`) stays on `claude-haiku-4-5-20251001` (`config.LEGACY_EXTRACTION_API_MODEL`): on published text the newer model would not credit the writing to the person on the legacy prompt; a legacy comparison is pending. On its first live test, three excerpts of a published autobiography gave 3 facts on Claude Haiku 5.5 against 24 on Claude Haiku 4.5; unrecognisable first-person prose gave 15 and 17.
- Upgrading: a turn-contract corpus extracted on Claude Haiku 4.5 gets Claude Haiku 5.5 facts from its next extraction (new or grown conversations, retried chunks) unless `BASELAYER_LLM_EXTRACTION` pins the earlier model. Done chunks are not re-run: the ledger's chunk hash does not depend on the model. `baselayer run` is unchanged: its model, and so its source fingerprint, stay the same.
- `BASELAYER_LLM_EXTRACTION` now reaches extraction; `config.EXTRACTION_API_MODEL` used to be a fixed literal.
- Sampling parameters are omitted for models that reject them (every 5-generation model, Fable, Mythos, Opus 4.7 and 4.8): on the sequential extraction call, in batch requests, and in `api_client.call_api`. Each of these sent `temperature`, which returns a 400 on those models.
- A model that thinks by default gets its own turn-path output budget (16 tokens per citable character, floor 8,000), because thinking shares `max_tokens`; Claude Haiku 4.5 keeps 6.4 and 2,000. If the legacy path is set to such a model (it has no re-chunk), its prompt-length budget, dynamic-cap budget and batch request are multiplied by 3, floored at 8,000.
- The extraction spend ceiling prices each call at its own model's published rate (`config.SPEND_RATES_BY_MODEL`, read 2026-10-19, with Claude Haiku 5.5's long-prompt card and the batch discount). It priced every call at Claude Haiku 4.5's rate. A model with no rate is refused while a ceiling is set.
- Usage entries in the run record carry the model that answered, the requested model, the stop reason, the refusal category and the number of thinking blocks, on the sequential and the batch path.
- A failed AUDN adjudication is counted (`response_failures` `audn_no_decision`) and marked, not silently stored as ADD; the fact is still kept. An API error that `call_anthropic` turns into no result is counted as `api_error`.
- The tension check in `baselayer run` stays on Claude Haiku 4.5 (`detect_contradictions.CONTRADICTION_CLASSIFIER_MODEL`); it used to follow the extraction model.
- `baselayer estimate` prices the legacy model (it estimates sequential legacy extraction, the `run` default), and the pilot the turn-contract model, both from the same table; the pilot no longer refuses a model other than Claude Haiku 4.5 when the table has its rate.

### Fixes from the 2026-12-22 code review
Install and first use:
- Installs on Windows with Python 3.12 and 3.13: `chromadb>=0.6,<2` and `numpy>=1.26,<3` (the old pins needed a C++ compiler there). A vector store written by chromadb 0.6 opens under 1.x.
- On Windows the first MCP `recall_memories` call returns. It used to wait until the client sent something else.
- `import` reads the service from the export's content: a Claude export (`.zip` or its `conversations.json`) is imported as one, every `conversations*.json` in a ChatGPT zip is read, and a file nothing can be imported from exits 1.
- The consent notice no longer says the API keeps nothing by default. `init --force` keeps the saved names and pronouns when none are given.

Text that was lost, or work reported as done when it was not:
- A chunk that stopped on `max_tokens` stays open until its re-chunked parts are recorded; a stop in between used to lose its text. Chunks already left that way are reopened by the next extraction.
- Turns added to a session while its extraction is running (a batch, or a sequential run) are recorded pending. The run exits 1 and the next one extracts them.
- `distill --resume-from` refuses a checkpoint written from other facts, or with another layer, model or prompt, and one that does not exist. The checkpoint is replaced whole.
- `author-from-package` refuses to reuse a layer or shard written from another package. `BASELAYER_REAUTHOR=1` still authors everything again.
- `author` exits 1 when a layer was not written, and never stores a reply cut off at the output limit (now 8,192 tokens, was 4,096).
- `run` stops before authoring when conversations failed to extract; `--accept-gaps` goes on without them, and `extract --retry-errors` tries them again. An unchanged rerun stops without authoring, as documented.
- `verify-spec` reads the static `**A1. NAME**` format. It exits 2 when it could read no claim from a layer, and 1 when a citation is missing or does not resolve.
- `verify` counts claims that cite nothing, and never passes a missing fact as within tolerance. `verify --vector --claim` keeps the other claims' links.
- `batch-extract --process` and `forget` exit 1 when there was nothing to process or hide. A tension check or back-check that failed is no longer counted as a clean result.

Where a claim comes from:
- On the static path each cited passage is filed under the claim it is in. `provenance --claim` and MCP `trace_claim` could show another claim's facts, or the previous version's. Author again to correct links already stored.
- A rater run is recorded blind only when the probe answered every question and reported nothing loaded; a refusal used to pass.
- `assemble` refuses the same tree given twice. An id cited as `[F-xxxxxxxx]` is recognised.
- On the older extraction paths a new fact is compared with live facts only. A statement made again after its first wording had been replaced used to be dropped as a duplicate of the hidden one.
- A fork's copied turns stay duplicates after the original transcript is deleted.
- The served brief keeps `[CONTESTED]`. MCP `trace_claim` hides facts hidden in `review`, and `review` now removes their vectors and marks the layers stale.

### Behavior changes (commands the documentation used to work around)
- `baselayer estimate` prices extraction from the dated rate table in `distillation/spend.py` (the configured model, its rate and the table date are printed) instead of its own table, which priced Haiku 4.5 at $0.80/$4.00 per MTok against $1/$5. It uses the same 3.5 characters per token as the billed estimates (it used 4). It no longer prints fixed "post-extraction" figures, which included a brief that `baselayer run` never composes, or the unsupported "typically within 2x". It now says what it does not cover: batch rates, turn-contract context and authoring. A model absent from the table prints no cost.
- `distill` without `--layer` still runs the `blind` control arm (the default value is unchanged), but now prints a warning on stderr saying so, and `--help` states the default. `baselayer distill` forwards `--layer` to the module only when it is given. An explicit `--layer blind` prints no warning.
- `distill` refuses to start, before facts load and before any model call, when the directory for `--out` or `--checkpoint` does not exist. The tree is written only after the last billed leaf, so a missing directory used to be found after the run had been paid for. The directory is not created for you. (`distill_batch` already creates its `--outdir`.)
- `verify-spec --rater cli` passes `--safe-mode` to each `claude -p` child when the installed CLI lists it in `claude --help` (detected once, free), as the consolidation builders already did. It keeps the user-scope `~/.claude/CLAUDE.md`, which can name the subject, out of the rater. On a CLI without the flag the run continues without it, prints a warning, and records `safe_mode: false` in the rater provenance. A run is still recorded blind only after a clean `--probe`. CLI-rater results from before this change were made without `--safe-mode` and are not like-for-like with later ones.
- MCP `trace_claim` now shows, under each linked fact, up to three of the fact's evidence spans (the person's own quoted words, with the turn id) and a count of any more. Only facts extracted under the turn contract carry spans; on a database without the `evidence_spans` column, or for a fact without spans, the output is as before (fact, tier, recurrence, link method, source conversation title).
- The notices after `forget` (the `forget` output and help, `stats`, the MCP `get_stats` text and server log, and the marker file's note) now say to regenerate the layers with `baselayer author`, and that `--compose` only rebuilds the optional brief. They said `baselayer author --compose`, though any re-author clears the marker for the layers it rewrites.
- The privacy notice `init` prints links https://www.anthropic.com/legal/privacy; the old /policies/privacy address returns 404.
- `distill`: when the tree cannot be archived beside the corpus, the run ledger (`distill_runs.jsonl`) is written beside `--out`. It used to raise `TypeError` at the very end, after every billed call, losing the ledger row.
- `.gitignore` now covers `data/distillation/`. In a clone the data root is the clone itself, and `distill` archives its trees (which carry the person's own words), run ledger and gaps manifests there; a planted file under it used to stage with `git add -A`.
- The `--help` lines of the archived `brief` and `chat` commands no longer call the brief "the current V4 unified brief" or refer to a "4-step pipeline".

### Behavior changes
- Injection canaries come only from the import config (`canary_strings`); the package carries no built-in canary string. A consolidation builder run or verification probe with no configured canary is refused rather than reported clean. The context gate id is now `context_gate/2`.
- `consolidate`'s default always-on phrases are now neutral ("Always", "In every exchange", "Any request, in any domain", "Almost every reply" and similar); a run that must reproduce an earlier output can pass its own list.
- ChromaDB telemetry is off. Every ChromaDB client is now built through `config.get_chroma_client()`, which passes `Settings(anonymized_telemetry=False)`. Previously all thirteen call sites used ChromaDB's default, which is on. A test fails if any source file builds a client another way.
- `baselayer run <file>` and `baselayer pipeline <subject>` now import the named source every time, through the importer's dedup. Previously both skipped import whenever any conversation already existed, then re-extracted, re-authored and reported success over a specification that excluded the new file. When nothing new is imported, nothing is waiting for extraction and a complete specification already exists, they stop before the cost estimate and say so; `--reauthor` regenerates anyway. A run interrupted between extraction and authoring still authors when re-run. The text and JSON importers also skip a file whose content is already stored, so the same file spelled by a different path is not imported twice. The completion message no longer points at the archived `chat` command.
- `forget` marks the specification stale. It writes `data/identity_layers/stale_after_forget.json`; any layer or brief file older than it is reported stale by `baselayer stats`, the MCP server log and `get_stats`, and a short notice in the served specification. Staleness is per file, by modification time: any re-author (`baselayer author`, or a `baselayer run` that authors) clears it for the layers it rewrites, with no `--compose` needed; a brief composed before the forget stays flagged until it is recomposed or removed. The help says forget hides facts, keeps raw conversation text, and does not regenerate layers.

### Documentation (follow-up to the README rewrite, no behavior change)
- `docs/core/ARCHITECTURE.md`, `PROJECT_OVERVIEW.md` and `FLOW_GUIDE.md` rewritten for the two paths: the three layers are the specification, the brief is optional and never written by `run`, and the MCP server serves only the static layers. Now linked from the README.
- MCP instructions: the docs no longer assert that clients truncate them; they say some clients may truncate long instructions and that `memory://specification` returns the full text.
- `user_corrections`: `docs/CORRECTIONS.md` now lists what writes and reads each type and column. Only `review` writes (type `flag`, read by nothing); retiring types and `match_patterns` are read but written by no command.
- Data root for a clone (editable or source install) is the clone itself, not `~/.baselayer`; vector provenance links every claim, not only uncited ones; only `forget` writes the stale marker; `zitkala_sa/` ships layer text only, so its fact ids cannot be resolved from the repository; specification size claims dropped or measured per path; private repository names removed from AGENTS.md and ORIENTATION.md; `docs/core/DISTILLATION.md` options table (`--db` is on `author-from-package` too) and em dashes; ROADMAP Ollama list replaced with what the code configures; the Anthropic privacy link updated.

### Documentation corrections (no behavior change)
- Reset advice corrected. The 0.5.0 entry below says a real reset is `forget --all` plus deleting the vector store. That is wrong: `forget` only hides facts and leaves the extraction log in place, so the next `extract` reports every conversation as already done and processes nothing (reproduced on a scratch corpus). The reset is `python -m baselayer.extract_facts --reset`, which deletes extracted facts, the extraction log, and the fact vectors, and keeps imported conversations and user corrections. It is irreversible and has no confirmation prompt. The safest clean start is pointing `MEMORY_SYSTEM_ROOT` at an empty directory. Help strings in `init --force`, the `init` notice, and the two stale-vector warnings in `extract_facts.py` (which named a nonexistent `baselayer extract --reset`) now say this.
- `forget` help and docs say it hides facts (soft delete). Raw conversation text stays, and specification layers already written are not regenerated (see Behavior changes: they are now marked stale).
- README evaluation note: the analysis plan was locked partway through the study, after most data had been collected. It is not a preregistration of the full study, and it specifies a seven-judge panel; the five-judge primary panel is not in it.
- README experimental quickstart now shows the arguments `distill`, `assemble`, and `author-from-package` require (`--out`, tree files, `--package`).
- Telemetry wording: Base Layer collects no usage data. ChromaDB, a dependency, has its own anonymized telemetry setting, on by default; earlier text said there was no telemetry while Base Layer left that setting on. Base Layer now turns it off (see Behavior changes).
- Removed test counts and estimated cost figures from prose. Cost depends on text volume and provider pricing.
- The data root is `MEMORY_SYSTEM_ROOT` (default `~/.baselayer` for an installed package), not the current directory; the run and serve recipes and AGENTS.md said otherwise.

### Added (turn contract, D-108)
- `docs/core/TURN_CONTRACT.md` (`turn-contract/1`): the interface for grounding every fact in the subject's own typed or spoken words.
- Import writes a `turns` table:
  - each turn records its speaker, taken from the source, and a voice class, assigned by deterministic detectors (`voice.py`, `turns.py`, `turn_import.py`);
  - pasted segments are excluded by default, with an allowlist by turn id;
  - new sources: Claude Code `history.jsonl` (prompts only) and meeting transcripts (the subject's speaker label comes from config);
  - grown sessions are re-imported and re-marked for extraction, and a rewritten source is flagged, not renumbered;
  - subject-specific signals, including injection canaries, live in a local import config (`import_config.py`), never in the package.
- Extraction under the turn contract (`extract --turn-contract` / `batch-extract --turn-contract`, or `BASELAYER_TURN_CONTRACT=1`):
  - chunks by whole turns with read-only preceding context, and only own-voice turns are citable;
  - a gate outside every exception handler stores a fact only if every evidence span names an own-voice turn, matches it verbatim, and is within length bounds;
  - rejections are counted by reason in a per-run record under `data/database/extraction_runs/`;
  - turn-mode defaults: the D-048 contamination filter off, no minimum message count, and grown conversations re-extracted. The fact count is set by `fact_count_mode` (below); the dynamic fact cap applies only in `capped` mode.
- Fact stamps on every fact: extraction model, prompt hash, git commit, repo-relative code path, plus the contract version on gated facts.
- `baselayer verify-spec` (`src/baselayer/verification/`, `docs/core/VERIFY_SPEC.md`):
  - post-specification verification that is read-only on the corpus;
  - deterministic checks, with voice mode decided per fact and every evidence span re-gated;
  - model-judged checks that are dry-run and priced by default.
- `author-from-package` supports Opus 5.5 through `--model`, with `--effort` and `--max-tokens`.

### Added (turn contract, later additions)
- Referent and subject handling at the gate: `subject_names` in the import config is required in turn mode; a gated fact whose other-person subject is not named in its spans is reassigned to the subject; a fact whose object is the subject's own configured name is rejected (`self_object`). All counted in the run record.
- Evidence kind per span (`prose` or `record`, by shape, never by a model). A fact whose every span is a record is stored with grounding `record_only`, kept for verification, and excluded from distillation by default (`--include-record-only` admits it).
- A practice tag on pasted own writing re-classed under the own-writing rule, carried onto facts; verification reports claims bounded to one practice.
- On a NOOP, the duplicate's evidence spans are appended to the surviving fact.
- `fact_count_mode` (`capped`, `none`, `coverage`, `coverage_fragments`; default `coverage`): whether the extraction prompt carries a fact count and whether facts past a per-chunk cap are truncated. The uncounted modes size each chunk's output budget from its citable characters.
- A chunk that stops on `max_tokens` is re-chunked at half the budget and retried once instead of being lost.
- The turn-path fact-count halt is replaced by a density report in the run record and a run-wide spend ceiling (`BASELAYER_SPEND_CEILING_USD`) checked before every sequential call.
- Measured API usage (input, output, cache tokens) is recorded per billed call and in totals, on the sequential and batch paths, the moment each response exists.
- Import: secrets are masked in every turn and title before comparison or storage (counts per kind, never the secret); pasted terminal sessions, pasted documents inside long turns, and code or machine output inside typed turns are classed as pasted, line by line where possible; pasted documents that carry typing traits can be re-classed as own writing (off by default); queued prompts are recovered as the subject's words; queued prompts an older client wrote with no origin can be imported inline behind an off-by-default switch, or as their own conversation (`import_originless_queued`), which moves no turn id that a stored fact cites; importers for recovered Claude Code sources (database copies of sessions, desktop agent sessions).
- `docs/core/DATA_TREATMENT_POLICY.md`: every assumption about what counts as the subject's own words, with its default and the switch that changes it.
- `python -m baselayer.pilot`: a stratified sample of not-yet-extracted conversations, priced before any call, run only with `--confirm-spend` and confirmed rates; planted known-bad sessions (`baselayer.turn_contract_fixtures`) check the import and the gate. Distillation and assembly refuse a fact base or tree holding planted facts unless `--allow-planted` is given.

### Added (chunk ledger)
- The chunk ledger (`extraction_chunks`, `src/baselayer/chunk_ledger.py`), on the turn-contract sequential and batch paths: every chunk is a checkpointed row (`pending`, `done`, `failed`, `quarantined`, `split`) with its identity (body pieces, input budget, turn prefix), the hash of its exact call input, attempts, last error and `facts_stored`. A chunk's facts, its row and the conversation's logged count (the sum over its done rows) commit in one transaction, so an interrupted run resumes at the first unsettled chunk. Done chunks are never called again; a chunk whose input hash changed runs again; a chunk that stops on max_tokens is `split` and its parts are rows of their own. It replaces `extraction_chunks_failed`, which is migrated on first use and dropped. The legacy (non-turn) paths are unchanged.
- A corpus extracted before the ledger has no rows: a conversation with an `extraction_log` row and no chunk rows counts as done, so a run, `--conv-id`, `batch-extract --process --resume` and an incremental submit make no call for it (tested on each).
- Quarantine: a chunk that fails its two retries (three attempts, counted across a split lineage), or that can no longer be rebuilt (`not_reproducible`), is `quarantined` and not retried automatically. Extraction exits 1 while any chunk is pending or failed and only warns on quarantined ones.
- `baselayer chunks list|retry|quarantine`: list chunks by status, requeue failed or quarantined chunks with their attempts reset, or quarantine one by hand. Naming the done legacy block of a migrated conversation to `chunks retry` (optional `--reason`) re-extracts nothing: it records a review request with the block id (`extraction_review_requests.block_id`, added by migration) and prints one line; the other named chunks are still requeued and the exit code is unaffected.
- `baselayer run` stops before authoring while the ledger holds quarantined chunks, unless given `--accept-gaps`. `distill` and `author-from-package` are not gated on quarantined chunks.
- Model tracking (design decision 2026-09-29): every ledger row records the extraction model that settled it. Work with no recorded model (a conversation logged before the ledger, with no row written, or a row settled before the column existed) takes its model from the `extraction_model` stamps of the facts it stored, at read time, with nothing rewritten; facts of several models, or of one beside unstamped facts, read `mixed(a,b,...)` with the count per model and are never resolved to one; no stamp at all reads `unknown`. The input hash stays model-free, so a model change re-runs nothing. Done work not made by the configured model is a backlog: `baselayer chunks list --backlog`, a one-line notice at the end of every extraction run (known by another model, mixed, unknown, and how many done blocks matched the configured model by fact stamps), and `baselayer chunks ack-model <block ids> | --conv-id | --all [--note]`, which records the acknowledgement with a timestamp per configured model (`extraction_model_acks`). Re-extraction stays a separate, deliberate action.
- Only content failures count toward quarantine: a truncated, unparseable (`json_decode`, `not_an_object`, `not_a_list`, `no_text`) or refused reply, or an input the API rejected (400, 413, 422, a batch `invalid_request_error`). Access failures (network, timeout, 429, 5xx, 529, 401/403, a batch result that expired or was canceled, an errored result of another type) leave the chunk `failed` with its error, add to a new `access_errors` column and never add an attempt; unclassified exceptions do not count either. On the turn path a call that still fails after its retries is re-raised to the chunk runner (instead of becoming `None`), so the row records why, with the error text; a part of a re-chunk that hits an outage is recorded failed and retryable instead of escaping the run.
- Naming an already extracted conversation (`python -m baselayer.extract_facts --conversation ID [--reason ...]`, or a pilot's `conv_ids`) re-extracts nothing: it prints why and records a review request (`extraction_review_requests`). There is no forced whole-conversation re-extract command.
- Coverage gaps are stated beside every authored artifact, never in its text: a gaps manifest (each quarantined chunk with conversation, block id, chunk key, why it failed, error text, attempts and model; the partial conversations; the run id) is written as `coverage_gaps_<spec_run_id>.json` beside the static layers and their history copies (the frontmatter carries only `spec_run_id`, a pointer, the count and `coverage_gaps_accepted`; the gap list is no longer in the frontmatter), beside every distillation tree, and as `coverage_gaps_<id>.json` plus a latest `coverage_gaps.json` beside `author-from-package` layers (the id hashes the packages and the gaps, with no clock, so a resumed run cannot leave a layer stamp pointing at another run's manifest) (`--db`, read-only, now also on `baselayer author-from-package`; without it the manifest says the ledger was not checked) with a pointer in each layer stamp.
- `baselayer chunks list --review`: every quarantined chunk with why it failed (truncated, unparseable, refusal, input_rejected, not_reproducible, manual) and its error text, plus the review requests.
- A conversation with any quarantined chunk is marked partial (conversation flag `extraction_partial`), not extracted: its `needs_extraction` mark is set, even if an earlier run had cleared it. `chunks quarantine` by hand marks it too; the flag is removed, and the mark cleared as before, once no chunk is quarantined.
- Batch: a result settles under the identity and input hash it was submitted with, so a prompt change between submit and process cannot orphan it; a consumed result, failed or not, is marked in `extraction_chunks_done`, and the ledger row says whether the chunk is done. `--resume` retries synchronously only the chunks that batch recorded as failed; a submitted chunk with no result is recorded pending. A batch state written before the ledger resumes through the migrated rows: its unconsumed failed result is consumed without being re-read, and the recorded chunk is called once. A split part or loose row whose `{conv_id}__b{block}` custom id would exceed the API's 64 characters is sent as `blk_{block_id}`. `extract_facts --reset` and a full `--process` clear the ledger.

### Added (distillation)
- Stamps on every leaf, tree, package, authored layer and brief: contract version, model, prompt hash, git commit, repo-relative code path, and an input hash over fact ids and fact text. Model and prompt hash are null on the package, which runs no model.
- One dated rate table (`distillation/spend.py`). A billed run refuses to start until the table's date is confirmed (`--rates-confirmed`) or rates are supplied (`--rate-in`, `--rate-out`), prints an estimate, and needs a spend ceiling at or above it (`BASELAYER_SPEND_CEILING_USD` or `--confirm-spend`). The ceiling is checked before every call, repairs and re-asks included.
- Distillation reads only facts about the person (`subject = 'user'`) by default; `--include-other-subjects` admits the rest, labelled as being about someone else.
- `distill_batch.py`: every layer's leaves in one Message Batches submission, validated, stripped and repaired with the same code as `distill.py`. The batch id is on disk before any waiting; a second submit from the same directory is refused; `--resume` collects the recorded batch, skips finished trees, and refuses a changed request count, model or exclusion list. It does not compare the design flags, so resume with the flags that submitted.
- Payload sharding: `distill.py` projects the leaf payload before the first leaf instead of stopping over the ceiling, and `assemble.py --shard-token-budget` splits an oversized package into shards along leaf ranges (nothing dropped); `author_from_package.py` authors each shard and concatenates the claims.
- `--exclude-ids FILE` on `distill`, `distill_batch` and `convergence`: removes listed fact ids from the population without touching the fact base. The file's sha256 and counts are stamped.
- Design options, all off by default, with prompts and prompt hashes byte-identical when unset: `--leaf-spans` shows each fact's verbatim own-word spans to the leaf and allows a checked `own_words` excerpt on singularities; `--partition episode` chunks by episode; `situation_first.py` authors predictions from named situations with code-routed evidence.
- Author quote gate (`author_from_package --quote-gate --db`, off by default): every quoted phrase in a claim must be in an own-voice span of a fact the claim cites, matched by whole words (a fragment of a word such as `'art'` in "start" does not match; the stamp records `match: word_boundary`). A quote of 3 or more words held by at most 5 other supplied facts has them auto-cited and recorded in `gate_added_citations`; any other failing quote loses its quote marks. There is no re-ask for quotes. Each quote's action and both bounds are stamped on the layer.
- Consolidation ships as `baselayer consolidate` (design decision 2026-10-17): from an authored specification it builds an always-on set, a duplicate grouping and a trigger index with no model call. The model-built trigger grouping and category assignment are optional inputs. Duplicates are recorded as a mapping; no claim text is rewritten. Serving the result into an agent session is not in this package (`docs/core/CONSOLIDATION.md`).

### Fixed (extraction)
- AUDN no longer compares against superseded facts and never overwrites an existing `superseded_by`.
- Turn contract, sequential and batch: a chunk whose call failed (an API error after retries, a refusal, an unparseable or schema-invalid reply, a part that truncated again after re-chunking) was dropped while its conversation was logged as extracted, and the run printed `Errors: 0`. It is now a `failed` row of the chunk ledger (below), never marked done; the conversation's other chunks are still stored. The run counts it as an error, lists it in the run record (`failed_chunks`, `chunks_failed_open`) and exits 1 after the record and batch state are written. The next run (sequential, or an incremental batch submit) and `batch-extract --process --resume` retry only the failed chunks; a retried chunk that truncates is re-chunked at half its own budget. A batch with no successful result also exits 1.
- `--conv-id` and `--conv-ids` sent a conversation with a failed chunk through a full re-extraction that replaced its logged count. They now run only its chunks that are not done, and the logged count is the sum over its done chunks.

### Fixed
- Seven live call sites read `response.content[0].text`, which breaks when a model returns a thinking block first. They now read text blocks by type through `api_client.response_text`.

### Changed (pipeline)
- The unified brief is no longer part of the automated flow. `author_from_package` authors the layers only; `--compose` builds the brief on request (`--no-compose` is still accepted and is now the default), and the printed estimate prices a compose call only when it will run. `baselayer run` stops after the layers and the traceability step. `baselayer compose` remains as a separate, optional command, and its help says so. The MCP `get_brief` tool reports a missing brief as optional rather than as a defect.

### Changed (documentation)
- Reset advice corrected everywhere. `forget --all` plus deleting the vector store is not a reset, because the extraction log survives (see P-05 in `docs/PIPELINE_ISSUES.md`). Build into a fresh corpus directory. The full extraction reset is `python -m baselayer.extract_facts --reset`.
- Test counts removed from prose; run `pytest tests -q`.

## 0.5.0 - 2026-08-18

### Added (interpretive distillation ships in this repository)
- New subpackage `baselayer.distillation`: `distill.py`, `assemble.py`, `author_from_package.py`, plus the script-only study harnesses `convergence.py` and `distill_batch.py`. Previously a separate repository, available on request; that caveat is now gone from the docs because it is no longer true.
- New CLI subcommands `distill`, `assemble`, and `author-from-package`. All are marked EXPERIMENTAL in their help text and module docstrings. `baselayer author` is unchanged and remains the shipped default; removing it is a separate decision that has not been made.
- Honest coverage statement, carried in code as well as docs: the suite covering distillation is 10 mutation tests over the citation audit (`tests/test_distillation_metrics_can_fail.py`); no test exercises `assemble.py`, `author_from_package.py`, `convergence.py` or `distill_batch.py`; most measurements behind the design come from a single 407-fact corpus; `distill_batch.py` and `convergence.py` do not call `validate()`, so their output is unstripped.
- Reference run records at `data/distillation_reference/` (`distill_runs.jsonl`, `convergence_30run.json`). Named `_reference` because a run archives its own ledger next to the corpus it reads, and the shipped records must not sit where a quickstart run from a clone would append rows.
- `pyproject.toml`: `baselayer.distillation` added to `packages`; new optional extra `semantic` (scikit-learn) for `distill --partition semantic`.
- Detail doc at `docs/core/DISTILLATION.md`; README and `docs/core/ARCHITECTURE.md` updated to describe one pipeline that ships whole.

### Changed (BREAKING: Chroma distance conversion requires the distance space)
- `config.chromadb_dist_to_similarity(dist, space)` now takes the collection's distance space as a required second argument, and raises `ValueError` on any value outside `cosine`, `l2`, `ip`. `config.collection_space(collection)` reads it off the collection's `hnsw:space` metadata.
- Collections in this project are not uniform. `memory_facts` is created cosine; `messages`, `turn_pairs` and `conversation_summaries` are left at Chroma's l2 default. The previous version applied the l2 formula to all of them.
- Measured against the live cosine `memory_facts` collection, the single formula inflated similarity by about 0.46 to 0.47 across the returned range, and it inverted the threshold decision: a distance of 0.5477 was reported as 0.8500 and passed a 0.85 gate whose true similarity is 0.4523.
- Three of five call sites query `memory_facts` and were wrong: `assemble_brief.py`, and two in `verify_provenance.py`. Those feed `verify`, `provenance` and `trace_claim`. An inflated similarity makes an unrelated fact look like supporting evidence, which is the failure this project's auditability claim cannot absorb.
- `space` has no default, on purpose. A default is what produced the defect: the wrong formula applied silently to the collection that mattered most.

### Migration notes
- Every caller of `chromadb_dist_to_similarity` must pass a space. Read it from the collection rather than assuming: `chromadb_dist_to_similarity(d, collection_space(coll))`. There is no compatibility shim; a missing argument is a `TypeError` and a guessed one is a `ValueError`.
- New tests at `tests/test_similarity_space.py`. Five tests in `test_unified_brief.py` changed to name the l2 behavior they actually assert.

### Changed (CLI accuracy)
- `init --force` help no longer claims to delete data. It drops nothing; the schema is `CREATE TABLE IF NOT EXISTS` throughout. (Corrected later: `forget --all` plus deleting the vector store is not a reset either, because the extraction log survives. See the Unreleased entry and P-05.)
- `run` is documented as the entry point. `pipeline` takes a registry `subject_id` and is the lower-level surface.

### Changed (documentation)
- README and `docs/core/ARCHITECTURE.md` rewritten around interpretive distillation as the authoring architecture.
- Personal material and third-party names removed from the public documentation tree.

---

## 0.4.0 - 2026-05-07

### Changed (resource simplification: inline structural layers)
- The `memory://specification` resource now returns CORE + ANCHORS + PREDICTIONS inline (~6 to 8K tokens) plus a brief manifest. The structural specification is fully loaded at session start; the model does not have to make routing decisions about layers it cannot see.
- Removed the `get_anchors` and `get_predictions` MCP tools. Their content is now part of the always-on resource.
- The `get_brief` tool remains on-demand because the unified narrative brief serves a different shape of query (broad self-reflective) and is large enough to keep behind a fetch.

### Why
- The 0.3.0 partial-serving design split CORE on the resource and ANCHORS/PREDICTIONS behind on-demand tools. Live use surfaced two issues. (1) The model had to make routing decisions about layers it could not see, leading to over- and under-fetching. (2) The token savings that justified the split (approximately 5K) are negligible in modern context windows. The proposal at `docs/reviews/mcp_titles_manifest_proposal_20260507.md` (gitignored) makes the structural argument; this release implements it.
- The `reason` parameter survives only on `get_brief` since it's the single remaining on-demand layer fetch.

### Migration notes
- External MCP clients that called `mcp__base-layer__get_anchors` or `mcp__base-layer__get_predictions` will receive "tool not found" errors. The same content is now in `memory://specification` payload.
- Per-session call-log shapes are unchanged. `get_help` still works; the agent guide section "When to fetch which layer" was simplified to reflect the single remaining on-demand fetch.

### Reproducibility
- The paper-version pin remains git tag `v0.2.0`. 0.4.0 is forward development; the paper does not cite it.

---

## Between 0.3.0 and 0.4.0 (included in the `v0.4.0` tag)

### Added (in-session spec-serving toggle)
- `baselayer serve enable | disable | status` CLI subcommand. Toggles whether the MCP server actually serves spec content without restarting Claude Code or the server.
- When disabled, the always-on `memory://specification` resource and the layer tools (`get_anchors()`, `get_predictions()`, `get_brief()`) return a polite disabled message instead of content. The model is told to continue helping without spec context. Other tools (recall_memories, search_facts, trace_claim, verify_claims, get_stats) keep working since they are fact-database queries, not spec serving.
- The toggle uses an on-disk state file at `~/.baselayer/serving_enabled`. The MCP server reads it on every call. Mid-session flips take effect on the next call; no restart required.

### Added (per-session call traces with reasons)
- Each running MCP server now writes to its own session directory at `~/.baselayer/sessions/<pid>/`, with `meta.json` (pid, parent_pid, start_time, cwd), `count` (live integer call count), and `log.jsonl` (append-only call log). Sessions persist on disk after the server exits; `count` is removed on clean shutdown but the log stays for analysis.
- Two simultaneously-open Claude Code windows now show independent counts in the statusline because each window's MCP server has its own session dir. The statusline locates its session by matching its own parent PID (Claude Code) against the recorded `parent_pid` in each session's meta.
- The three layer tools (`get_anchors`, `get_predictions`, `get_brief`) now require a `reason: str` parameter. The model must provide a one-sentence rationale for each fetch ("user weighing a job offer that involves a values trade-off"). Reasons are persisted in the per-session log, giving a record of *when in the conversation* the model decided it needed each layer and *why*. The parameter was previously optional with default ""; per integration feedback (`docs/reviews/mcp_integration_feedback_20260507.md`), making it required forces the calling agent to articulate intent before it can fetch.
- `baselayer log list | show | tail | stats` CLI subcommand for analyzing call traces. `list` enumerates all sessions; `show <pid>` prints the full call log for a session; `tail --pid X --limit N` shows the last N calls; `stats` aggregates calls-by-tool across all sessions.
- The previous single-file counter at `~/.baselayer/mcp_session_count` is replaced by the per-session counter at `~/.baselayer/sessions/<pid>/count`. The old file is no longer used and can be deleted manually if it exists.

### Documentation
- `recipes/serve_specification_via_mcp.md` now includes a "Verifying the server is actually running" section. The Claude Code `/mcp` dialog has been observed reading "off" or "needs reconnect" while the server was responsively answering tool calls; readers are directed to `claude mcp list` or to ask the model to call a Base Layer tool as authoritative health checks. The `/mcp` dialog is for Anthropic-managed cloud connectors only; local stdio servers are managed via the CLI.

---

## 0.3.0 - 2026-05-06

### Changed (MCP partial-serving refactor)
- The `memory://specification` MCP resource now returns the CORE layer (Communication and Context) plus a manifest of available tools, rather than the full specification. Baseline MCP context cost drops from approximately 5,000 to 10,000 tokens to approximately 1,500 to 2,500 tokens. The full specification remains accessible via tools.
- The `memory://identity` deprecated alias continues to return identical content to `memory://specification` (i.e., it now returns the partial-serving payload too).

### Added
- `get_anchors()` MCP tool: returns the ANCHORS layer (foundational beliefs and worldview, approximately 2,500 tokens).
- `get_predictions()` MCP tool: returns the PREDICTIONS layer (situational behavioral predictions, approximately 2,500 tokens).
- `get_brief()` MCP tool: returns the unified narrative specification (approximately 3,000 tokens).
- Call logging: every MCP resource read and tool invocation logs to stderr at INFO level. Format: `[base-layer] INFO: mcp_call name=<name> [k=v ...]`. Tail the Claude Code MCP log to monitor usage in real-time.
- Spec-loading workflow documentation at `docs/internal/spec_loading_workflow.md`.

### Breaking
- The `memory://specification` resource content shape changed. Any client that hardcoded the assumption that the resource returns the full specification (rather than calling the new tools to fetch the rest) will see partial content. The manifest in the new payload describes the recovery path explicitly.

### Reproducibility
- This is a 0.3.0 release. The paper-version pin is git tag `v0.2.0`. The same source is also vendored into the `memory-study-repo` at `./baselayer/` for paper readers. Base Layer is not currently on PyPI; the `baselayer` name is held by an unrelated project. Paper readers install via `pip install git+https://github.com/agulaya24/BaseLayer.git@v0.2.0` or use the vendored copy.

---

## 0.2.0 - 2026-05-06 (paper version)

This release is the immutable reference state corresponding to the "Beyond Recall" research paper. The git tag `v0.2-paper-2026` points at this commit. Future work continues under semver, with all paper-cited surfaces (URLs, MCP URIs, CLI flags, filesystem paths) preserved as aliases indefinitely.

### Changed (Phase A: vocabulary alignment, non-breaking)
- Docstrings, comments, log strings, MCP resource descriptions, and CLI help text now use "specification" / "the three layers" / "behavioral specification" instead of "identity model" / "identity brief" / "identity layers." No filesystem, database, or API changes; existing installs work without migration.
- MCP server: `memory://specification` is now the canonical resource URI. `memory://identity` continues to work as an alias forwarding to the same handler.
- Repo cleanup: `docs/` consolidated to four sibling directories (`core/`, `eval/`, `archive/`, `internal/`); top-level cleaned of backup folders, internal handoff files, and out-of-scope working directories.
- Standard OSS files added: `CODEOWNERS`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `.editorconfig`, `ROADMAP.md`.
- Token range standardized at 5,000 to 10,000 tokens across all user-facing documentation.

### Deprecated
- The MCP resource URI `memory://identity` is deprecated in favor of `memory://specification`. Both currently return identical content; the alias will be retained for the foreseeable future to preserve compatibility for any external MCP client that hardcoded the old URI.

### Reproducibility
- This version is tagged `v0.2.0` on GitHub and vendored into the `memory-study-repo` at `./baselayer/`.
- Paper readers can reproduce the experiments via `pip install git+https://github.com/agulaya24/BaseLayer.git@v0.2.0` or by cloning the study repo and running `pip install -e ./baselayer`.
- Base Layer is not on PyPI; the `baselayer` name there is held by an unrelated project. The git-install path is the canonical install method for the paper-cited version.

### Roadmap
- Phase B (planned, non-breaking): add `data/specifications/` directory alongside `data/identity_layers/`; both read on load. Add `specification.md` output filename alongside `brief_v4.md`. Add `--specification-only` CLI flag alongside `--identity-only`. Will ship as `0.3.0`.
- Phase C (planned, non-breaking): website adds `/api/specifications/{subject}` endpoint alongside the existing `/api/identity/{subject}`. Both serve the same handler. Documented with the website, not in this repository.

---

## 0.1.1 - 2026-04-22

### Package surface cleanup
- Removed dev-internal subpackages from the shipped distribution: `baselayer.archive`, `baselayer.archive.dead_pipeline_steps`, and `baselayer.experiments` are no longer included in `pip install baselayer`. Directories remain on disk for developers.
- `pyproject.toml` `[tool.setuptools] packages` reduced to `["baselayer"]` with matching `exclude-package-data` entries to keep archive/experiment assets out of the wheel.
- Version bumped `0.1.0` -> `0.1.1` to reflect the narrowed public surface.

---

## Unreleased

### Planned
- **D-056 Tier 3**: Quality gate between extraction and storage (reject hedging, low-density, LLM artifacts)
- **Cross-provider blind evaluation**: Claude / ChatGPT / Gemini comparison
- **Fact correction UI/CLI**: `baselayer correct` command to flag, edit, or supersede individual facts. Current `user_corrections` table exists but has no user-facing interface. Triggered by S62 finding: aspirational facts ("aspires to a long-term personal goal" rec:93) and situational facts ("lives in a particular city" rec:24) were promoted into identity layers as confident biographical claims. Need: (1) CLI to list/search/edit/supersede facts by ID, (2) corrections cascade to layers on next authoring cycle, (3) hybrid verification: heuristic term-match + Haiku semantic check on composed brief vs source facts

---

## 2026-03-02

### Unified Brief Composition (S62)
- `baselayer compose`: Opus compresses 3 deployed layers + identity-tier facts into a unified narrative brief
- `UNIFIED_BRIEF_COMPOSITION_PROMPT` encodes 3 eval-proven properties: concrete autobiographical mechanisms, characteristic inner tensions, pragmatic framing
- Anti-anachronism constraint prevents modern professional vocabulary for historical subjects
- `store_unified_brief()` writes `brief_v4.md` with YAML header + Injectable Block format
- `baselayer author --compose` chains composition after layer generation
- Pipeline step count: 13 → 14 (COMPOSE inserted as Step 12)

### MCP + Brief Assembly Unified Brief Preference (S62)
- `get_identity_brief()` (MCP) now tries unified brief first, falls back to three-layer concatenation
- `get_current_identity()` (assemble_brief) adds priority 0 check for unified brief before layers
- Both paths gracefully degrade: unified brief → three layers → "no identity layers found"

### Eval Infrastructure Upgrades (S62)
- **Judge panel:** Multi-model judging (`--judges sonnet/opus/haiku/all`) with per-model output files and consensus scoring (mean across judges, disagreements >1 point flagged)
- **C2-AP ablation:** Anchors+predictions combination added to ablation conditions
- **CM condition:** Claude Memory Import comparison: loads `claude_memories.txt` wrapped in `<userMemories>` XML
- **Length normalization:** `--max-tokens` arg caps response length, per-token-normalized scores in analysis
- **Anachronism check:** Binary PASS/FAIL in public figure judge prompt with specific term listing

### Anti-Anachronism in Predictions (S62)
- Added to both `PREDICTIONS_PROMPT` and `PREDICTIONS_SINGLE_DOMAIN_PROMPT`
- Prohibits modern professional vocabulary (e.g. "optimizes workflows," "leverages synergies") for historical/non-professional subjects

### Testing (S62)
- 27 new tests in `test_unified_brief.py` (319 → 392 total, 365 pre-existing + 27 new)
- Covers: composition prompt properties, store format, MCP preference/fallback, manifest, config, C2-AP ablation, CM condition, judge panel consensus math, anachronism check

---

## 2026-03-01

### Verification + Testing (S57)
- `verify_provenance.py`: vector audit + claim verification + NLI verification
- `baselayer verify` CLI command (vector, claims, individual claim by ID)
- FTS5 full-text search virtual table (`memory_facts_fts`) with auto-sync triggers
- `baselayer rebuild-fts` CLI command for FTS index rebuilding
- Test suite expanded: 85 → 319 tests (test_unit.py, test_edge_cases.py, test_mcp.py, test_privacy.py, test_author_provenance.py, test_checkpoint.py, test_batch_extract.py, test_llm_provider.py)
- `EXTRACTION_CAP_SCALING_REVIEW.md`: implementation review, confirms current caps are sufficient
- `SCORE_FACTS_REFACTOR_PLAN.md`: O(N*M) refactor plan, deferred until 10x scale
- `MULTI_PROVIDER_PLAN.md`: comprehensive multi-provider implementation plan (D-052)
- `README_REVIEW_S57.md`: README draft review

---

## 2026-02-28

### Provenance + Lexicon (S55-S56)
- `layer_claim_provenance` and `claim_verification` database tables with indexes
- `[F-xxx]` fact IDs embedded in authoring prompts for traceability
- `parse_provenance_from_layer()` and `store_provenance()` in author_layers.py: authoring-time capture
- `trace_claim` MCP tool for on-demand provenance queries
- `baselayer provenance` CLI command (summary + `--claim ID` trace)
- `lexicon_schema.yaml` + `lexicon.yaml` created

### Pipeline Upgrades (S55-S56)
- **Relationship extraction:** 8 new predicates (47 total), 30+ aliases, entity map hints: targets 0.8% → 3-5%
- **Extraction cap scaling:** 4-tier (10/20/35/50 facts), input budget (12K-24K chars) based on conversation length
- **Temporal recurrence dedup:** 24h windowing, `windowed_recurrence` column: 20 mentions in one day = 1 recurrence
- **ChromaDB:** L2 → cosine distance metric across 10 files
- **`api_client.py`:** Centralized API singleton + retry + logging, 19 scripts migrated

### Multi-User Validation (S53-S54)
- **User B V4:** 36 newsletter posts → 309 active facts → 77.7/100
- **User C V4:** 9 journal entries → 76 active facts → 81.7/100
- **N=3 proof complete:** conversations, newsletter posts, journal entries: all 77-82/100
- Case study: V4 layers used 26% fewer tokens than raw data with structurally superior responses

### Contamination Fixes (S55)
- Removed hardcoded axioms from store_anchors.py: now file-based loading
- Removed hardcoded inter-axiom conflicts from author_layers.py: derived from actual anchors
- Removed user-specific cluster descriptions from assemble_brief.py
- Fixed extract_facts.py `len(messages) < 2` → `< 1` for single-message journals

### Anonymization (S56)
- 23 Python files + 27 docs files swept for personal data
- `.gitignore` updated for sensitive files
- `entity_map.json`, `PROGRESS.md`, `docs/versions/` excluded from repo

### Code Quality (S55-S56)
- D-059 RESOLVED: Keep trading data (~46% redundancy, needs tighter consolidation)
- Security audit: config path validation, LIKE metacharacter escaping, XML delimiters in extraction prompts
- Entity map `_user_pronouns` field: pronoun-aware layer authoring
- Batch re-extraction DONE (S51): all 1,892 conversations re-extracted with structured triples
- V4 identity layers DONE (S52): cycle_003, 78.5/100 Collective score

---

## 2026-02-26

### Structured Extraction (D-056 Tier 2)
- Replaced free-text extraction with structured `{subject, predicate, object, qualifier}` triples
- Constrained predicates enforce keyword-rich, machine-parseable facts (31 at launch, now 47)
- Predicate normalization maps LLM variants to canonical forms
- New database columns: `predicate`, `object_text`, `qualifier`
- `fact_text` reconstructed from structured fields for full downstream compatibility
- Eval harness tested 4 prompt variants on 16 conversations: Variant D scored 85/100 in adversarial review

### Scoring Data Integrity Fix
- Discovered and fixed inflated recurrence scores across all 4,106 facts
- Root cause: generic template language ("The user is interested in...") produced keywords that matched hundreds of unrelated conversations
- Expanded stop words, re-scored entire fact base
- Fixed `sys.stdout` import side effects across 6 scripts that broke test capture

---

## 2026-02-25

### Agent Pipeline for Identity Authoring (D-054)
- Multi-agent identity authoring: Sonnet generates, three isolated Opus agents refine, confer, undergo 4-persona adversarial review, then revise
- True agent isolation: separate context windows, no cross-visibility between layer agents
- 13 artifacts per cycle stored in `data/identity_layers/runs/`
- First cycle deployed as v3: ANCHORS 82.3, CORE 77.3, PREDICTIONS 75.8 (78.4/100 overall)

### Blind Generation and Layer Versioning (D-053)
- Identity layers now generated blind: no prior output shown to the generation model
- Eliminates 26% verbatim anchoring measured when prior output was visible
- Mandatory versioning: every generation stored with full metadata and history naming

### Multi-Provider LLM Support (D-052)
- Provider abstraction layer for Anthropic, Google, OpenAI
- Cross-provider evaluation harness with blind comparison
- Cost analysis across all providers: tier step identified as 64% of pipeline cost

### Identity Evaluation Harness
- 10 test prompts across identity-relevant scenarios
- With-brief vs without-brief vs GPT-native-memory comparison framework
- Paste packets for cross-provider testing

### Domain Balance (D-055)
- 25% category cap prevents any single topic from dominating identity layers
- Reduced trading over-indexing: 39% → 32% in PREDICTIONS, 23% in CORE

---

## 2026-02-25 (Earlier)

### CLI Packaging and MCP Server
- `pip install baselayer` with CLI subcommands (19 at initial packaging, now 25)
- MCP server: identity layers as always-on Resource (~3,500 tokens), `recall_memories` as on-demand Tool, `search_facts` and `get_stats` tools
- `baselayer-mcp` entry point for MCP client configuration

### CORE Prompt Restructuring (D-050)
- CORE layer rewritten as 4-section directive communication guide
- Sections: Communication Approach, Context Modes, Narrative Orientation, Essential Context

### Code Quality Overhaul
- 87 `conn.close` → `contextlib.closing` across 38 files
- Bare excepts eliminated
- MCP thread safety verified
- F-string SQL injection vectors eliminated (0 remaining)

### Evaluation Framework Design
- 6-phase evaluation plan covering brief utilization, regression detection, identity benchmarking
- Confirmed no existing identity benchmarks: KnowMe-Bench (Jan 2026) is closest attempt

### Security and Infrastructure
- Database indexes: 18 applied across all query-heavy tables
- Scope backfill: all 4,106 facts tagged with interaction scope (0 NULL)
- Data isolation via `MEMORY_SYSTEM_ROOT` environment variable for multi-user support

---

## 2026-02-23

### Initial Release
- Full 13-step pipeline: Import → Extract → Embed → Score → Classify → Tier → Contradictions → Consolidate → Anchors → Author → Review → Assemble → Serve
- Multi-source ingestion: ChatGPT exports, Claude Code sessions, Claude web conversations, journals, text files
- AUDN fact lifecycle: Add, Update, Delete, NOOP operations with entity resolution
- Five-dimension classification: fact type, commitment depth, knowledge tier, temporal state, scope
- Three-layer identity architecture: ANCHORS (epistemic axioms), CORE (communication guide), PREDICTIONS (behavioral patterns)
- Automated Collective review: Sonnet self-review + Opus 4-persona adversarial panel
- Contradiction detection: embedding similarity filter + Opus judgment (1,562 pairs judged)
- Enrichment consolidation: union-find clustering with canonical selection
- Brief assembly: ~5,000 tokens in ~100ms, no API calls
- 9 confirmed epistemic axioms
- User correction system with permanent enforcement at extraction time
- Apache 2.0 license
