"""Author the layers from handoff packages; compose a unified brief only on request.

The brief is optional and off by default (`--compose` builds it; `--no-compose` is accepted and
is the default). The layers are the specification; the brief restates them as prose, and on the
runs measured nearly every brief assertion was already a layer claim. Compose is kept, with the
contradictions union below, for anyone who asks for the brief.

EXPERIMENTAL. Only the API call shape and response handling of `call_structured` are tested
(tests/test_author_from_package_call_shape.py, fake client, no API); authoring quality is not.
See baselayer/distillation/__init__.py for the full status.

🎯 WHAT WAS MISSING. Distillation produced trees. `assemble.py` turned trees into a package.
Nothing read the package. This closes it: render the package into the layer's own prompt, author,
then, with --compose, compose the three layers WITH THE CONTRADICTIONS UNION.

🚨 WHY COMPOSE GETS THE CONTRADICTIONS AND THE LAYER AUTHORS' OUTPUT IS NOT ENOUGH.
The three layer authors are blind to each other by design: layers are allowed to contradict, and
contradictions are meant to be detected rather than prevented. That makes compose the ONLY node
in the pipeline that can see across all three. What it receives is three finished prose layers --
which is the form in which a tension has already been smoothed by three independent summarisers.
A contradiction between what someone believes and what they do can surface in ANCHORS as a
contested axiom and in PREDICTIONS as an unreliable expectation, and no layer author can see
that pairing. Handing compose the carried contradictions costs nothing, since they are already
computed, and gives it the one thing it has never had.

⚠️ THE PACKAGE IS RENDERED AS STRATA, NOT FLATTENED. The author must be able to tell a
majority-verified singularity from a single-run one, and a fact every run dismissed from one
they disagreed about. Flattening would discard exactly what the multi-run design bought and
would hand the author a pile it cannot weigh.
"""
import argparse
import io
from collections import Counter
import json
import os
import sys

# This module now lives inside the baselayer package and imports nothing from it, so the
# old walk-up-to-the-checkout shim is gone (from here, it resolved to a path that does not
# exist). BASELAYER_SRC is still honoured so a caller can pin which checkout resolves first.
_src = os.environ.get("BASELAYER_SRC")
if _src:
    sys.path.insert(0, _src)
elif not __package__:
    # Run as a plain script: pin THIS checkout's src/ so the stamp helper is the running code's,
    # not whatever `baselayer` happens to be installed (a different checkout on this machine).
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import anthropic
from baselayer import turn_contract as _tc
from baselayer.distillation import spend as _spend


def render(pkg, max_themes=None):
    """Render a handoff package as labelled strata.

    🚨 max_themes WAS 400 AND IT SHOWED THE AUTHOR 8% OF THE EVIDENCE.
    On a 37,839-fact corpus the package carries 4,954 themes collected mechanically from 631
    leaves; the author saw 400, immediately after a log line reporting how many had been
    collected. This is the FIFTH unnamed cap of the same class found in this codebase, after a
    hardcoded 15-facts-per-category selector cap, an unnamed limit=20 in a retrieval tool schema,
    the display truncations, and [:6] ids per theme. Each looked like formatting; each bounded
    something load-bearing.
    ✅ Default None: show everything. Measured payload at that size is ~700K tokens against a 1M
    window, so it fits, and the assertion at the end of this function makes truncation a run
    failure rather than a silent default.
    """
    L = []
    L.append("DISTILLED EVIDENCE for the %s layer. Every fact in the corpus passed through a "
             "summarisation pass and received a recorded disposition; nothing below was "
             "selected by a retrieval query.\n" % (pkg.get("layer") or "?").upper())
    if pkg.get("verified_meaningful", pkg["n_runs"] > 1):
        L.append("Assembled from %d independent runs. Threshold for 'verified' is presence in "
                 ">= %d of them.\n" % (pkg["n_runs"], pkg["min_runs_for_verified"]))
    else:
        # AT n=1 THE THRESHOLD IS 1 AND EVERY SINGULARITY MEETS IT. Telling the author these
        # are "verified" asserts corroboration a single run cannot supply, over material that
        # is 57-62% run-specific. Say what is true instead.
        L.append("Assembled from %d run. THERE IS NO CORROBORATION: the majority threshold is "
                 "%d, which every singularity meets automatically. Nothing below is replicated. "
                 "57-62%% of single-run singularities are resampling noise, so treat the whole "
                 "singularity section as CANDIDATES.\n"
                 % (pkg["n_runs"], pkg["min_runs_for_verified"]))

    others = pkg.get("other_subject_ids") or {}
    if others:
        # Facts about other people, admitted as context (distill --include-other-subjects).
        # Labelled wherever they appear so none is read as a trait of the person.
        L.append("%d facts below are about OTHER PEOPLE, not the person. They are labelled "
                 "(ABOUT <name>, NOT THE PERSON) and are context only: never state one as the "
                 "person's own trait, and never rest a claim on them alone.\n" % len(others))

    def _about(fid):
        return "(ABOUT %s, NOT THE PERSON) " % others[fid] if fid in others else ""

    def _words(s):
        # T1 (--leaf-spans): the person's own words for this singularity, checked at the leaf
        # against that fact's evidence spans. Absent on a default package, so nothing changes.
        return '   own words: "%s"' % s["own_words"] if s.get("own_words") else ""

    L.append("\n## THEMES  (%d statements across %d runs, NOT de-duplicated)\n" %
             (len(pkg["themes"]), pkg["n_runs"]))
    L.append("The runs restate the same claims in different words. Judge which say the same "
             "thing BY READING them; automated matching scored real 7-of-9 agreement at 0-24%% "
             "and would mislead you. `run` marks which pass produced each.\n")
    # 🚨 THE 6-ID CAP WAS AN UNNAMED LITERAL AND IT SILENTLY BOUNDED THE EVIDENCE.
    # `[:6]` in a formatting expression. The author cannot cite an id it was never shown, so ids
    # 7+ were unciteable while the gate happily accepted the full set. Fourth instance of the
    # same shape, after the 15-facts-per-category selector cap, the unnamed limit=20 in a
    # retrieval tool schema, and the display caps.
    #
    # 🎯 AND IT SETTLES THE CITATION QUESTION: a theme resting on 60 facts cannot honestly cite 6.
    # Stating the COUNT beside the ids is what makes "these are the basis" distinguishable from
    # "these are a sample", which is the difference between a citation and a gesture.
    for t in pkg["themes"][:max_themes]:
        fids = t.get("fact_ids") or []
        tags = " ".join("[F-%s]" % f for f in fids)
        oth = [f for f in fids if f in others]
        L.append("- [run %s] %s  (rests on %d fact%s) %s%s"
                 % (t.get("from_run"), t["statement"], len(fids),
                    "" if len(fids) == 1 else "s", tags,
                    ("  [cites facts about others: %s]"
                     % ", ".join("F-%s (%s)" % (f, others[f]) for f in oth)) if oth else ""))

    if pkg.get("verified_meaningful", pkg["n_runs"] > 1):
        L.append("\n## SINGULARITIES, VERIFIED  (%d, in >= %d of %d runs, VERBATIM)\n"
                 % (len(pkg["singularities_verified"]), pkg["min_runs_for_verified"],
                    pkg["n_runs"]))
    else:
        L.append("\n## SINGULARITIES, UNREPLICATED  (%d, from a single run, VERBATIM)\n"
                 % len(pkg["singularities_verified"]))
    L.append("Facts no theme covers, carried unparaphrased. A fact can be decisive and appear "
             "exactly once; frequency is not significance.\n")
    for s in pkg["singularities_verified"]:
        L.append("- [F-%s] %s%s   (%d/%d runs)%s" % (s["fact_id"], _about(s["fact_id"]),
                                                      s["verbatim"], s["runs"], pkg["n_runs"],
                                                      _words(s)))

    L.append("\n## SINGULARITIES, UNVERIFIED  (%d, single-run)\n"
             % len(pkg["singularities_unverified"]))  # all shown; no cap
    L.append("⚠️ 57-62%% of single-run singularities are resampling noise. Treat as candidates, "
             "not evidence. Use only if a verified item or a theme corroborates.\n")
    for s in pkg["singularities_unverified"]:
        L.append("- [F-%s] %s%s%s" % (s["fact_id"], _about(s["fact_id"]), s["verbatim"],
                                      _words(s)))

    L.append("\n## CONTRADICTIONS  (%d, union, NEVER resolved)\n" % len(pkg["contradictions"]))
    L.append("🚨 DO NOT RESOLVE THESE. Where this person's stated belief conflicts with reported "
             "action, that gap IS the finding. Carry it, name it, do not smooth it.\n")
    for c in pkg["contradictions"]:
        L.append("- %s  %s vs %s" % (c.get("tension", ""), c.get("a_fact_ids") or [],
                                     c.get("b_fact_ids") or []))

    L.append("\n## SET ASIDE\n")
    L.append("%d facts every run judged not load-bearing for this layer. %d are CONTESTED: some "
             "runs dismissed them and others kept them, and that disagreement is information.\n"
             % (len(pkg["dismissed_by_all_runs"]),
                pkg.get("dismissed_CONTESTED_total", len(pkg["dismissed_CONTESTED"]))))
    out = "\n".join(L)

    # 🚨 NO-TRUNCATION ASSERTION. Five unnamed caps of this class were found in this codebase,
    # four of them by accident. This turns the whole class into a test: what was COLLECTED must
    # equal what is RENDERED, or the run fails. The requirement is a quality gate proving the
    # layer author either sees ALL the information or sees a compressed version of ALL of it.
    # This answers the first half mechanically. The second half (an explicit collapse) is a
    # separate build and must not be assumed to have happened.
    if max_themes is None:
        miss_t = sum(1 for t in pkg["themes"]
                     if (t.get("statement") or "")[:60] not in out)
        sings = pkg["singularities_verified"] + pkg["singularities_unverified"]
        miss_s = sum(1 for x in sings if ("[F-%s]" % x["fact_id"]) not in out)
        if miss_t or miss_s:
            raise SystemExit(
                "TRUNCATION BETWEEN PACKAGE AND PROMPT: %d of %d themes and %d of %d "
                "singularities did not reach the rendered text. The author would have been "
                "given less than was collected, while the log reported the collected number."
                % (miss_t, len(pkg["themes"]), miss_s, len(sings)))
    return out


# 🚨 CITATION IS ENFORCED BY THE SCHEMA, NOT REQUESTED IN THE PROMPT.
# Measured on claude-opus-5: an explicit "CITATION IS MANDATORY" directive, with ids supplied in
# the exact [F-xxx] format the layer prompt declares, produced ZERO citations across anchors,
# core, predictions AND the composed brief. A frontier model, a mandatory instruction, the
# pre-matched format, nothing. Earlier work in this project already recorded prose self-citation
# as unreliable at ~57% faithfulness; the measurement here says the honest number can be zero.
#
# 🎯 SO THE LAYER IS AUTHORED AS A TOOL CALL, NOT AS PROSE. With strict:true the API GUARANTEES
# tool_use.input validates against this schema, so a claim object CANNOT be emitted without its
# fact_ids field. That is not the model choosing to comply; it is the API refusing to produce
# anything else.
#
# ⚠️ THE ONE LIMIT, AND IT IS WHY THE POST-CHECK STAYS: JSON-schema numeric and array constraints
# (minItems) are NOT supported by structured outputs, so the schema can require the FIELD but not
# that the array is NON-EMPTY. The gate is therefore three parts and all three are load-bearing:
#   1. schema requires the field        -- API-enforced, cannot be violated
#   2. a post-check for non-empty AND resolvable against the ids the package actually supplied
#   3. reject and re-ask naming the violation; RAISE after N attempts
# Part 3 already exists one level down (distill.py leaves validate, re-ask, record
# schema_fail_final). The authoring hop had no equivalent and accepted whatever came back.
#
# THE REQUIREMENT, stated plainly: emitting the citation is mandatory, output is not accepted
# until it is emitted, and citations and provenance are required at EVERY output level --
# leaves, layers and brief alike.
CLAIM = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "Stable short id, e.g. A1, C2, P3."},
        "name": {"type": "string", "description": "Short name in UPPERCASE, words separated by single spaces, e.g. CONFIRMATION BEFORE ACTION. Three to five words."},
        "statement": {"type": "string", "description": "The claim itself, in prose."},
        "active_when": {"type": "string", "description": "When this applies. May be empty."},
        "fact_ids": {"type": "array", "items": {"type": "string"},
                     "description": "The fact ids this claim rests on, taken VERBATIM from the "
                                    "evidence. A claim with no ids cannot be audited and is not "
                                    "acceptable output."},
        "contested": {"type": "boolean",
                      "description": "True if the evidence contradicts itself here. Carry the "
                                     "tension; do not resolve it."},
    },
    "required": ["id", "name", "statement", "active_when", "fact_ids", "contested"],
    "additionalProperties": False,
}
LAYER_SCHEMA = {
    "type": "object",
    "properties": {
        "layer": {"type": "string"},
        "preamble": {"type": "string", "description": "One paragraph framing. May be empty."},
        "claims": {"type": "array", "items": CLAIM},
    },
    "required": ["layer", "preamble", "claims"],
    "additionalProperties": False,
}


# 🚨 THE AUTHORING PATH HAD NO API RETRY. Two of three stability runs died on a transient
# `overloaded_error` and lost their whole layer set. This is the IDENTICAL defect already fixed
# in distill.py, where a 631-chunk run died at chunk 380 and discarded every completed leaf: the
# retry was added to distillation and never carried across to its sibling.
#
# 🎯 A FIX APPLIED TO ONE CODE PATH AND NOT ITS SIBLING. Third instance of that shape, after the
# compose evidence map that was assigned and never read, and the node schema fixed in the
# validator while the prompt kept asking for the removed field. Enumerate the call sites, then fix.
_TRANSIENT = ("overloaded_error", "rate_limit_error", "api_error", "timeout")


# 🚨 FORCED TOOL USE IS GONE ON CLAUDE OPUS 5.5 (and Fable 5.1): tool_choice {"type": "tool"}
# returns a 400 before any work is done ("tool_choice: type "tool" and "any" are not supported
# for this model."). Demonstrated against this function on 2026-09-24. So the call is now
# tool_choice AUTO + strict:true on the tool + an explicit system instruction naming the tool.
#   - strict:true keeps the guarantee this file rests on: IF the model calls the tool, the input
#     validates against the schema, so a claim cannot exist without its fact_ids field.
#   - auto does NOT guarantee a call, so "no tool_use block" is now a checked, retryable outcome
#     inside the SAME attempt budget as the citation gate (never extra resends of the payload).
#   - The system line is the steer that forced tool_choice used to supply. It lives here, not in
#     the callers, because the compose prompt never named its tool at all.
# ⚠️ DO NOT add eager_input_streaming to this tool. With it on, the API stops validating tool
# input, which silently removes the schema guarantee the citation gate depends on.
# ⚠️ Model-agnostic: the same request shape is valid on claude-opus-5 and claude-opus-5-5.
# No `thinking` param is ever sent (adaptive is the default on both; `disabled` 400s on 5.5).
# Effort IS sent explicitly: 5.5 defaults to `medium` where Opus 5 defaults to `high`, so
# omitting it would silently change how hard the author thinks when the model id changes.
# The run's per-call spend guard (spend.SpendGuard), set by main() before any client exists.
# `_stream_with_retry` is the one place every authoring and compose request is sent from, so
# the ceiling is checked there: before the first attempt AND before every re-ask, each of which
# re-sends the whole package.
_GUARD = None

_STEER = ("Respond ONLY by calling the %s tool, exactly once, with the complete output. "
          "Do not write any prose outside the tool call.")


def _stream_with_retry(cl, model, maxtok, tool, msgs, tries=5, tool_name="emit_layer",
                       effort="high"):
    import time
    if not effort:
        # An omitted effort silently falls back to the model's own default (medium on Opus 5.5),
        # which changes how the layer was authored without anything recording it.
        raise ValueError("effort must be set explicitly (low|medium|high|xhigh|max)")
    kw = {"output_config": {"effort": effort}}
    if _GUARD is not None:
        _GUARD.check(len(json.dumps(msgs)) + len(_STEER % tool_name) + len(json.dumps(tool)),
                     maxtok)
    for n in range(1, tries + 1):
        try:
            # disable_parallel_tool_use: at most one emit_layer call. With auto tool choice the
            # model could otherwise split a layer across two calls; the second is not read.
            with cl.messages.stream(model=model, max_tokens=maxtok, tools=[tool],
                                    tool_choice={"type": "auto",
                                                 "disable_parallel_tool_use": True},
                                    system=_STEER % tool_name,
                                    messages=msgs, **kw) as st:
                r = st.get_final_message()
            if _GUARD is not None:
                _GUARD.record(r.usage.input_tokens, r.usage.output_tokens)
            return r
        except Exception as e:
            if not any(t in str(e) for t in _TRANSIENT) or n == tries:
                raise
            wait = min(60, 2 ** n)
            print("    transient API error, retry %d/%d in %ds" % (n, tries, wait), flush=True)
            time.sleep(wait)


# Rates are NOT defined here: spend.py holds the one dated table, which the operator confirms
# per run (--rates-confirmed) or overrides (--rate-in/--rate-out). An unlisted model is refused.


class AuthoringRefused(RuntimeError):
    """The model declined (stop_reason == "refusal"). Not retried: resending the same payload
    (up to ~700K tokens) to be declined again is pure cost."""


def call_structured(cl, model, prompt, schema, supplied, maxtok=16000, tries=3,
                    tool_name="emit_layer", effort="high", usage=None, items_key=None,
                    quote_gate=None, quote_stats=None):
    """Author via a strict tool call, then VERIFY AT THE OUTPUT and re-ask on failure.

    `supplied` is the set of fact ids the package actually handed this author. An id outside it
    was not evidence this run saw, so it is a fabrication and fails the gate exactly as a missing
    id does.

    Response handling, in order, every attempt:
      refusal     -> raise AuthoringRefused (with stop_details), no retry
      max_tokens  -> raise, no retry: the same request truncates the same way; thinking shares
                     max_tokens, so raise --max-tokens or lower --effort
      no tool_use -> one rejected attempt, re-asked fresh within `tries`
      citations   -> the gate below, unchanged
      quotes      -> only with `quote_gate` (quote_gate.QuoteGate), after the citations pass,
                     and NEVER a re-ask: a quote whose words are in an own-voice span of a
                     supplied fact the claim does not cite gets that fact auto-cited (and
                     recorded in the claim's `gate_added_citations`); any other unfound quote
                     loses its quote marks (the words stay). Counts by reason go into the
                     `quote_stats` dict.
    Blocks are selected by type, never by index: on 5-generation models thinking blocks come
    first. Re-asks are fresh single-turn requests, so no thinking block is ever replayed and
    preserved-thinking history rules cannot apply.

    The returned token counts are the SUM over every attempt. They used to be the accepted
    attempt's alone, so a layer that took three tries reported a third of what it cost. Pass a
    dict as `usage` to also receive the attempt count.
    """
    if usage is None:
        usage = {}
    usage.update(input_tokens=0, output_tokens=0, attempts=0)
    tool = {"name": tool_name, "description": "Emit the authored output.",
            "strict": True, "input_schema": schema}
    msgs = [{"role": "user", "content": prompt}]
    last = ""
    for attempt in range(1, tries + 1):
        r = _stream_with_retry(cl, model, maxtok, tool, msgs, tool_name=tool_name,
                               effort=effort)
        usage["attempts"] += 1
        usage["input_tokens"] += r.usage.input_tokens
        usage["output_tokens"] += r.usage.output_tokens
        if r.stop_reason == "refusal":
            sd = getattr(r, "stop_details", None)
            # On SDK 0.79.0 stop_details is not a typed field and arrives as a plain dict.
            get = (lambda k: sd.get(k)) if isinstance(sd, dict) else (lambda k: getattr(sd, k, None))
            raise AuthoringRefused(
                "model %s REFUSED (category=%s): %s" % (model, get("category"), get("explanation")))
        if r.stop_reason == "max_tokens":
            raise RuntimeError(
                "TRUNCATED at max_tokens=%d (out=%d). Thinking counts toward max_tokens; raise "
                "--max-tokens or lower --effort. Not retried: the same request truncates the "
                "same way." % (maxtok, r.usage.output_tokens))
        uses = [b for b in r.content if getattr(b, "type", None) == "tool_use"]
        if len(uses) > 1:
            # Taking the first would silently drop the rest of the layer. Reject the attempt.
            last = ("you called the %s tool %d times. Emit the whole output in exactly ONE "
                    "call." % (tool_name, len(uses)))
            print("    ATTEMPT %d REJECTED: %d tool_use blocks" % (attempt, len(uses)), flush=True)
            msgs = [{"role": "user", "content": prompt + chr(10) + chr(10)
                     + "YOUR PREVIOUS ATTEMPT WAS REJECTED: " + last}]
            continue
        blk = uses[0] if uses else None
        if blk is None:
            last = ("you did not call the %s tool (stop_reason=%s). The output is accepted "
                    "only as a %s tool call." % (tool_name, r.stop_reason, tool_name))
            print("    ATTEMPT %d REJECTED: no tool_use block, stop_reason=%s"
                  % (attempt, r.stop_reason), flush=True)
            msgs = [{"role": "user", "content": prompt + chr(10) + chr(10)
                     + "YOUR PREVIOUS ATTEMPT WAS REJECTED: " + last
                     + " Emit the whole output again by calling the tool."}]
            continue
        data = blk.input
        claims = ((data.get(items_key) or []) if items_key
                  else (data.get("claims") or data.get("sections") or []))
        naked = [c.get("id") or c.get("heading", "?") for c in claims
                 if not (c.get("fact_ids") or [])]
        bogus = sorted({f for c in claims for f in (c.get("fact_ids") or [])
                        if _tc.bare_fact_id(f) not in supplied})
        # 🚨 THE GATE WAS ALL-OR-NOTHING AND THAT IS THE WRONG SHAPE. A single malformed id
        # (e.g. `fe1bfda`, seven hex chars instead of eight) killed an otherwise sound layer
        # carrying 475 valid citations, three times, then failed the run. A layer with hundreds
        # of good citations and one typo is not a failed run.
        # 🎯 So: STRIP the unrecognised ids, KEEP the layer, and REPORT the count so the rate
        # stays visible. Same rule the leaves already follow -- stripping fixes the artifact and
        # must not hide the measurement. Only a layer with NO valid citations still fails.
        dropped = 0
        for c in claims:
            # stored without the brackets, which every reader of the layer JSON would trip on
            keep = [str(f).strip().strip("[]").strip() for f in (c.get("fact_ids") or [])
                    if _tc.bare_fact_id(f) in supplied]
            dropped += len(c.get("fact_ids") or []) - len(keep)
            c["fact_ids"] = keep
        still_naked = [c.get("id") or c.get("heading", "?") for c in claims
                       if not (c.get("fact_ids") or [])]
        if claims and not still_naked:
            cited = {_tc.bare_fact_id(f) for c in claims for f in c["fact_ids"]}
            print("    citations: %d claims, ALL cited, %d distinct ids, %d unrecognised dropped"
                  % (len(claims), len(cited), dropped), flush=True)
            if quote_gate is not None:
                # QUOTE GATE (design T1): quote marks assert the person's own words, so each
                # quoted phrase must sit in an own-voice span of a fact its claim cites. It
                # corrects the claims in place and never rejects the attempt.
                # Deliberately outside any exception handler: a failure here must stop the run.
                _quote_gate_step(quote_gate, quote_stats, claims, supplied, attempt)
            return data, usage["input_tokens"], usage["output_tokens"]

        if not claims:
            problem = "you emitted zero claims"
        elif still_naked:
            problem = ("these claims carry NO fact ids: %s. Every claim must cite the evidence "
                       "it rests on." % ", ".join(still_naked))
        elif bogus:
            problem = ("these ids appear in no evidence you were given: %s. Cite only ids that "
                       "are present in the evidence above." % ", ".join(bogus[:10]))
        else:
            cited = {_tc.bare_fact_id(f) for c in claims for f in c["fact_ids"]}
            print("    citations: %d claims, ALL cited, %d distinct ids, 0 fabricated"
                  % (len(claims), len(cited)), flush=True)
            return data, usage["input_tokens"], usage["output_tokens"]
        last = problem
        print("    ATTEMPT %d REJECTED: %s" % (attempt, problem[:110]), flush=True)
        # RE-ASK FRESH RATHER THAN THREADING A CONVERSATION. Accumulating assistant turns broke
        # the tool_use/tool_result pairing on the second rejection: "tool_use ids were found
        # without tool_result blocks immediately after". Thinking is on by default on Opus 5, so
        # r.content carries a thinking block alongside the tool_use and the pairing is fragile.
        # A fresh call with the violation appended is simpler, cannot desynchronise, and costs
        # the same -- the prompt is re-sent either way.
        msgs = [{"role": "user", "content": prompt + chr(10) + chr(10)
                 + "YOUR PREVIOUS ATTEMPT WAS REJECTED: " + problem
                 + " Emit the whole layer again with that corrected."}]
    # 🚨 A LAYER WITH NO RESOLVABLE CITATIONS IS A FAILED RUN, NOT A RUN WITH A GAP.
    raise RuntimeError("CITATION GATE FAILED after %d attempts: %s" % (tries, last))


def _quote_gate_step(gate, stats, claims, supplied, attempt):
    """The quote check on an accepted attempt, correcting `claims` in place. No re-ask.

    `uncited_span` (the person's words, in a supplied fact the claim does not cite) of at least
    AUTO_CITE_MIN_WORDS words and at most AUTO_CITE_MAX_HOLDERS holders: the holding facts are
    auto-cited and recorded in the claim's `gate_added_citations`. Every other finding (a
    shorter or widely held uncited quote, `not_found`, `elided`): the quote marks are removed,
    the words kept as paraphrase. Each quote's action is recorded. The claims are then
    re-checked and anything still flagged is counted as `residual_after_gate` (expected 0)."""
    from baselayer.distillation import quote_gate as _qg
    if stats is None:
        stats = {}
    n = len(gate.phrases(claims))
    found = gate.check(claims, supplied)
    by = _qg.record(stats, attempt, n, found)
    act = [(f, _qg.disposition(f)) for f in found]
    cite = [f for f, a in act if a == "auto_cited"]
    rest = [f for f, a in act if a != "auto_cited"]
    added = gate.auto_cite(claims, cite) if cite else 0
    stripped = gate.strip(claims, rest) if rest else 0
    residual = gate.check(claims, supplied) if found else []
    stats["auto_cited"] = stats.get("auto_cited", 0) + added
    stats["final"] = {"attempt": attempt, "quotes_checked": n, "passed": n - len(found),
                      "flagged": len(found), "by_reason": dict(by),
                      "auto_cited": added, "quote_marks_stripped": stripped,
                      "residual_after_gate": len(residual),
                      "by_action": dict(Counter(a for _, a in act)),
                      "auto_cited_claims": [{"claim": f.claim_id, "field": f.field,
                                             "phrase": f.phrase, "action": "auto_cited",
                                             "fact_ids": ["F-%s" % i for i in f.source_ids]}
                                            for f in cite],
                      "stripped": [{"claim": f.claim_id, "field": f.field, "phrase": f.phrase,
                                    "reason": f.reason, "action": a,
                                    "holders": len(f.source_ids)}
                                   for f, a in act if a != "auto_cited"]}
    if found:
        print("    quotes: %d checked, %d fact id(s) auto-cited for %d uncited quote(s), quote "
              "marks removed from %d phrase(s): %s"
              % (n, added, len(cite), stripped, dict(Counter(a for _, a in act))), flush=True)
    else:
        print("    quotes: %d checked, all found in the cited facts' own-voice spans" % n,
              flush=True)
    if residual:
        print("    quotes: WARNING %d quote(s) still flagged after the gate: %s"
              % (len(residual), [(f.claim_id, f.field, f.reason) for f in residual]),
              flush=True)
    return None


def render_claims(d):
    """Render the structured layer to markdown, ids inline so the artifact is auditable too.

    🚨 TWO CITATION SHAPES, BOTH REQUIRED, NEITHER REPLACES THE OTHER.
    This module emitted inline [F-xxxxxxxx] tags while the verification tooling
    (`parse_provenance_from_layer` -> `generate_verification_questions` -> `verify_claims`)
    only reads `provenance: [F-xxx, ...]` lines. The result was a spec with 115 resolving
    citations on which `verify_claims` reported "No verification questions generated" --
    byte-identical to what a healthy run with zero claims reports, so the whole check
    family was a silent no-op on this pipeline's own output.
      - The inline tags STAY: the citation gate in this file and compose's `supplied` set
        (the [0-9a-f]{8} findall over the layer text) both read them, and the gate has
        fired correctly on real runs.
      - The `provenance:` block is ADDED per claim: it is the line every parser in the
        repo already understands (author_layers, verify_provenance, seed_industry all
        split the same comma list).
    """
    L = ["# %s" % (d.get("layer") or "").upper(), "", d.get("preamble") or "", ""]
    for c in d.get("claims") or []:
        fids = [_tc.bare_fact_id(f) for f in c.get("fact_ids") or []]
        ids = " ".join("[F-%s]" % f for f in fids)
        L.append("## %s %s%s" % (c["id"], c["name"], "  (CONTESTED)" if c.get("contested") else ""))
        L.append("")
        L.append(c["statement"])
        if c.get("active_when"):
            L.append("")
            L.append("*Active when:* %s" % c["active_when"])
        L.append("")
        L.append("*Evidence:* %s" % ids)
        L.append("")
        if fids:
            L.append("provenance: [%s]" % ", ".join("F-%s" % f for f in fids))
            L.append("")
        # A citation the quote gate added (the quoted words sit in that fact's own-voice span)
        # is listed apart, so the artifact never presents it as the author's choice.
        if c.get("gate_added_citations"):
            L.append("*Citations added by the quote gate:* %s"
                     % " ".join("[%s]" % f for f in c["gate_added_citations"]))
            L.append("")
    return chr(10).join(L)


def call(cl, model, prompt, maxtok=16000):
    with cl.messages.stream(model=model, max_tokens=maxtok,
                            messages=[{"role": "user", "content": prompt}]) as st:
        r = st.get_final_message()
    t = next((b.text for b in r.content if getattr(b, "type", None) == "text"), "")
    if not t:
        raise RuntimeError("empty text, stop_reason=%s out=%d"
                           % (r.stop_reason, r.usage.output_tokens))
    return t, r.usage.input_tokens, r.usage.output_tokens, r.stop_reason


# 🚨 COMPOSE WAS THE LAST UNGATED HOP AND THE BRIEF HAD NEVER CARRIED A CITATION.
# An earlier change built an evidence map for compose, assigned it to `ev`, and NOTHING EVER READ
# IT. The chain was not closed at compose; the claim that it was is withdrawn. A mechanical prompt
# audit found it by grepping for the variable, which is the check that should precede the claim.
#
# 🎯 Compose now uses the SAME contract as the layers: a strict tool schema whose every section
# requires the ids it rests on, plus the same non-empty and non-fabricated gate, plus a raise.
# ⚠️ The ids compose may cite are exactly the ids its input layers cited. It cannot introduce
# evidence, because it never sees the corpus. That makes its `supplied` set the union of the
# layer citations, and any id outside it is a fabrication by construction.
BRIEF_SECTION = {
    "type": "object",
    "properties": {
        "heading": {"type": "string"},
        "body": {"type": "string",
                 "description": "The section text. Attach the ids INLINE after the sentence "
                                "they support, in the form [F-xxxxxxxx], so a reader can tell "
                                "which statement rests on which evidence. A trailing list is a "
                                "bibliography, not a citation."},
        "fact_ids": {"type": "array", "items": {"type": "string"},
                     "description": "Ids this section rests on, carried forward from the layer "
                                    "claims it draws on. Do not introduce an id not present "
                                    "in the layers above."},
    },
    "required": ["heading", "body", "fact_ids"],
    "additionalProperties": False,
}
BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "sections": {"type": "array", "items": BRIEF_SECTION},
        "carried_contradictions": {
            "type": "array", "items": {"type": "string"},
            "description": "Tensions that appear in more than one layer, named and NOT "
                           "resolved. You are the only node that can see across all layers.",
        },
    },
    "required": ["title", "sections", "carried_contradictions"],
    "additionalProperties": False,
}


def render_brief(d):
    L = ["# %s" % (d.get("title") or "Behavioral specification"), ""]
    for sec in d.get("sections") or []:
        ids = " ".join("[F-%s]" % _tc.bare_fact_id(f) for f in sec.get("fact_ids") or [])
        # 🚨 EACH PIECE OF EVIDENCE ATTACHES TO THE SPECIFIC STATEMENT IT SUPPORTS, not to the
        # bottom of the section: a trailing list is a bibliography, not a citation. Ids now sit
        # inline in the body; the trailing line is the union, kept only so the audit has a
        # complete set to resolve.
        L += ["## %s" % sec["heading"], "", sec["body"], "",
              "*All evidence in this section:* %s" % ids, ""]
    con = d.get("carried_contradictions") or []
    if con:
        L += ["## Carried contradictions", "",
              "These tensions appear in the evidence and are deliberately not resolved.", ""]
        L += ["- %s" % c for c in con] + [""]
    return chr(10).join(L)


def layer_prompt_parts(pkg, quote_rule=False):
    """The layer prompt as a list of lines; the last element is the rendered package. One
    builder for authoring and for the up-front estimate. `quote_rule` (--quote-gate) adds one
    line stating the quote rule the gate enforces; off, the prompt is unchanged."""
    lay = pkg["layer"]
    # 🚨 DO NOT REUSE THE PROSE LAYER PROMPT VERBATIM UNDER A TOOL SCHEMA.
    # The first strict-schema run failed all three attempts because the prose ANCHORS prompt
    # carries its own detailed markdown output-format instructions, and the tool schema demands a
    # different shape. Given two incompatible output contracts the model produced neither:
    # it emitted CORE-shaped ids (M1, C1) under the ANCHORS prompt, then fabricated
    # F-COUNT-407 and F-INPUT-EMPTY, which is the model describing its INPUT rather than
    # the subject. Two contracts, one job.
    #
    # 🎯 So keep the layer DIRECTIVE (what this layer is for, which is judgment the schema
    # cannot carry) and drop the format instructions (which the schema now owns).
    DIRECTIVE = {
        "anchors": "AXIOMS this person reasons FROM, not about: pre-set certainties that "
                   "narrow what they will consider before situation-specific information "
                   "arrives. Name them A1, A2, ... Load-bearing means: it constrains what "
                   "they treat as settled.",
        "core": "HOW this person communicates, what context they carry, and what an AI must "
                "know to interpret them. Biography counts here. Name them C1, C2, ... "
                "Load-bearing means: it changes how you would read something they said.",
        "predictions": "HOW this person responds to SPECIFIC SITUATIONS. Name them P1, P2, "
                       "... Each `active_when` must name a concrete, recognisable "
                       "circumstance. Load-bearing means: it lets you anticipate a concrete "
                       "behaviour in a nameable circumstance.",
        # A 'blind' tree is the CONTROL ARM: distilled with no layer directive. It is the default
        # for distill.py, so without this key the documented default path dies with a bare
        # KeyError. The directive says plainly that it is a control, because its dispositions
        # are not comparable to a directed arm's and a reader must not treat its output as a layer.
        "blind": "NO LAYER DIRECTIVE. This is the CONTROL ARM. Write what the evidence supports "
                 "about how this subject operates, generally. Name the claims B1, B2, ... Load-bearing "
                 "means: it bears on how they operate. Output from this arm is a control and is not "
                 "comparable to a directed layer.",
    }[lay]
    _P = [
        "You are authoring the %s layer of a behavioural specification." % lay.upper(),
        "",
        DIRECTIVE,
        "",
        "Emit it by calling the emit_layer tool. The tool schema defines the output "
        "shape; do not write prose outside the tool call.",
        "",
        "EVERY CLAIM MUST CARRY THE FACT IDS IT RESTS ON, copied exactly from the "
        "evidence below. A claim with no ids cannot be followed back to its evidence, "
        "and the entire value of this specification is that any statement in it can be. "
        "Do not invent ids and do not cite an id that does not appear below.",
        "",
        "Mark contested: true where the evidence disagrees with itself. Carry the "
        "tension; do not resolve it.",
        "",
        # 🚨 THESE FOUR WERE DROPPED WITH THE FORMAT INSTRUCTIONS AND SHOULD NOT HAVE BEEN.
        # Trimming the prose prompt's markdown scaffolding was right; these four are
        # constraints the schema cannot express, and prior ablation testing established the
        # first two as load-bearing. The cleanup deleted something measured to matter.
        (os.environ.get("BASELAYER_BROAD_CLAIMS") and
         "BREADTH: state each claim broadly, at the level of a general disposition. Prefer "
         "wide claims that cover much of this person's record over narrow ones tied to "
         "specific circumstances." or
         "DOMAIN-AGNOSTIC: state each claim so it applies across this person's whole life, "
         "not only the domain the evidence happened to come from."),
        "Do not name philosophy or psychology frameworks. Describe the behaviour.",
        "Write in the third person, using they/them.",
        "DERIVE ONLY FROM THE EVIDENCE BELOW. Do not add what you know about people in "
        "general.",
        "",
        render(pkg),
    ]
    if quote_rule:
        from baselayer.distillation.quote_gate import PROMPT_RULE
        _P[-1:-1] = [PROMPT_RULE, ""]
    sh = pkg.get("shard")
    if sh:
        # One of several shards of this layer's package (assemble.shard). Inserted before the
        # evidence, so the prompt hash covers it.
        _P[-1:-1] = [
            "SHARD %d OF %d. The evidence below is one of %d contiguous parts of this layer's "
            "evidence (leaves %d to %d), split because the whole does not fit one request. The "
            "other parts are authored separately and the claims are concatenated; a later step "
            "reads all of them. Do not state that anything is absent from this person's record "
            "because it is absent here." % (sh["index"], sh["of"], sh["of"],
                                            sh["leaf_range"][0], sh["leaf_range"][1] - 1),
            ""]
    return _P


def load_packages(paths):
    """[(layer, [package, ...])], one entry per layer. A shard manifest (assemble.py over its
    budget) expands to its shard files, in shard order; a plain package is a list of one."""
    groups = []
    for p in paths:
        d = json.load(open(p, encoding="utf-8"))
        if d.get("shard_manifest"):
            here = os.path.dirname(os.path.abspath(p))
            parts = [json.load(open(os.path.join(here, n), encoding="utf-8"))
                     for n in d["shards"]]
            idx = [pk["shard"]["index"] for pk in parts]
            if idx != list(range(1, len(parts) + 1)) or any(
                    pk["shard"]["of"] != len(parts) or pk["layer"] != d["layer"] for pk in parts):
                raise SystemExit("shard manifest %s is inconsistent (indexes %s)" % (p, idx))
            groups.append((d["layer"], parts))
        else:
            groups.append((d["layer"], [d]))
    return groups


def refuse_duplicate_layers(groups):
    """Two packages for one layer would overwrite each other's layer; refused."""
    seen = [g[0] for g in groups]
    if len(set(seen)) != len(seen):
        raise SystemExit("more than one package for a layer: %s" % seen)


_PREFIX = {"anchors": "A", "core": "C", "predictions": "P", "blind": "B"}


def combine_shards(lay, parts):
    """Concatenate shard layers into one layer. No model call and no collapse: claims keep their
    text and citations, are renumbered in shard order, and record the shard they came from."""
    claims, pre = [], []
    for meta, d in parts:
        if d.get("preamble"):
            pre.append("(shard %d of %d) %s" % (meta["index"], meta["of"], d["preamble"]))
        for c in d.get("claims") or []:
            claims.append(dict(c, shard=meta["index"], shard_claim_id=c.get("id")))
    for n, c in enumerate(claims, 1):
        c["id"] = "%s%d" % (_PREFIX.get(lay, "X"), n)
    return {"layer": lay, "preamble": chr(10).join(pre), "claims": claims,
            "shards": [dict(meta, claims=len(d.get("claims") or [])) for meta, d in parts]}


def _shard_path(outdir, pk):
    sh = pk["shard"]
    return os.path.join(outdir, "%s.shard%02dof%02d.json" % (pk["layer"], sh["index"], sh["of"]))


def _shard_stamp(pk, model, effort, quote_rule):
    """What a shard's claims were written from and by: kept beside the shard, because the layer's
    stamp is written later, by whichever run finds every shard done."""
    return {"input_hash": _tc.json_input_hash(pk), "model": model, "effort": effort,
            "prompt_hash": _tc.prompt_hash(chr(10).join(layer_prompt_parts(pk, quote_rule)[:-1]))}


def _write_json(path, data):
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(path + ".tmp", path)


def _read_stamp(path):
    try:
        return json.load(open(path[:-len(".json")] + ".stamp.json", encoding="utf-8"))
    except (OSError, ValueError):
        return None


def refuse_stale_outputs(groups, outdir, model, effort, quote_rule):
    """A layer or shard already in --outdir is reused, so an interrupted run does not pay twice.
    It must have been written from THIS package: after a re-distill, the old claims would cite
    facts the new package does not hold, and shards would be stamped with the new package's
    hash. Refused before any call. A layer with no stamp file is still reused with a warning
    (nothing records what it was written from, and nothing claims to)."""
    if os.environ.get("BASELAYER_REAUTHOR"):
        return
    stale = []
    for lay, parts in groups:
        js = os.path.join(outdir, "%s.json" % lay)
        if os.path.exists(js) and os.path.exists(os.path.join(outdir, "%s.md" % lay)):
            st = _read_stamp(js)
            now = (_tc.json_input_hash([_tc.json_input_hash(pk) for pk in parts])
                   if len(parts) > 1 else _tc.json_input_hash(parts[0]))
            if st is not None and st.get("input_hash") != now:
                stale.append("%s (written from another package)" % os.path.basename(js))
            continue
        for pk in parts if len(parts) > 1 else []:
            sp = _shard_path(outdir, pk)
            if not os.path.exists(sp):
                continue
            st, now = _read_stamp(sp), _shard_stamp(pk, model, effort, quote_rule)
            if st is None:
                stale.append("%s (no stamp: what it was written from is not recorded)"
                             % os.path.basename(sp))
            else:
                diff = [k for k in now if st.get(k) != now[k]]
                if diff:
                    stale.append("%s (different %s)" % (os.path.basename(sp), ", ".join(diff)))
    if stale:
        raise SystemExit(
            "--outdir %s holds output that this run did not write and cannot reuse: %s. Use a "
            "new --outdir, or set BASELAYER_REAUTHOR=1 to author every layer again (it replaces "
            "the files, hand edits included). Nothing was sent." % (outdir, "; ".join(stale)))


def _supplied(pkg):
    s = {x["fact_id"] for x in pkg["singularities_verified"]}
    s |= {x["fact_id"] for x in pkg["singularities_unverified"]}
    for t in pkg["themes"]:
        s |= set(t.get("fact_ids") or [])
    for c in pkg["contradictions"]:
        s |= set(c.get("a_fact_ids") or [])
        s |= set(c.get("b_fact_ids") or [])
    return s


def _main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", action="append", required=True,
                    help="handoff package json; repeat once per layer")
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--model", default="claude-opus-5",
                    help="authoring+compose. Compose is 0.24%% of pipeline cost, so the best "
                         "model here is effectively free.")
    ap.add_argument("--effort", default="high",
                    choices=["low", "medium", "high", "xhigh", "max"],
                    help="output_config.effort, sent explicitly. Default high = what Opus 5 ran "
                         "at when effort was omitted; Opus 5.5 would otherwise default to medium.")
    ap.add_argument("--max-tokens", type=int, default=None,
                    help="per-call ceiling for layers (compose gets 1.5x). Thinking counts toward "
                         "it. Default 64000 layers / 96000 compose (capped at 128000).")
    ap.add_argument("--compose", action="store_true",
                    help="OPTIONAL, off by default: also compose the unified brief from the "
                         "authored layers (one more call). The layers are the specification.")
    ap.add_argument("--no-compose", action="store_true",
                    help="accepted for older scripts; not composing is now the default")
    ap.add_argument("--quote-gate", action="store_true",
                    help="check every quoted phrase in a claim against the own-voice evidence "
                         "spans of the facts that claim cites (reads --db). No re-ask: a quote "
                         "of 3+ words found in at most 5 other supplied facts auto-cites them "
                         "(recorded per claim as gate_added_citations); any other unfound quote "
                         "loses its quote marks. Off by default.")
    ap.add_argument("--db", default=None,
                    help="the corpus memory.db the packages were built from (--quote-gate; "
                         "also read, read-only, for the coverage gaps manifest: without it "
                         "the coverage gaps manifest says the chunk ledger was not checked)")
    _spend.add_rate_args(ap)
    _spend.add_spend_args(ap)
    a = ap.parse_args()
    # Thinking shares max_tokens and Opus 5.5 thinks more per turn than Opus 5, so the Opus 5
    # sizing (16000/24000) truncates. The request streams, so a higher ceiling costs nothing
    # unless used. 128000 is the output cap; compose at 1.5x would 400 above it.
    lmax = a.max_tokens or 64000
    cmax = min(128000, int(a.max_tokens * 1.5)) if a.max_tokens else 96000
    os.makedirs(a.outdir, exist_ok=True)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

    # Every package is read BEFORE the client exists, so a version mix is refused at no cost.
    # One specification is built from facts gated under one turn contract, or from none; a
    # package written before stamps existed counts as unversioned (contract §7).
    groups = load_packages(a.package)
    packages = [pk for _, parts in groups for pk in parts]
    try:
        contract_version = _tc.single_contract_version(
            ((pk.get("stamp") or {}).get("turn_contract_version") for pk in packages),
            "the input packages")
    except _tc.MixedContractVersions as e:
        raise SystemExit("MIXED CONTRACT VERSIONS: %s" % e)
    refuse_duplicate_layers(groups)
    refuse_stale_outputs(groups, a.outdir, a.model, a.effort, a.quote_gate)
    # QUOTE GATE: every supplied id is resolved against the database before any client exists,
    # so a wrong path or a missing fact refuses the run instead of passing claims unchecked.
    qgate, qinfo = None, None
    if a.quote_gate:
        from baselayer.distillation import quote_gate as _qg
        if not a.db:
            raise SystemExit("--quote-gate needs --db (the corpus memory.db)")
        try:
            spans, qinfo = _qg.load_spans(a.db, sorted({i for pk in packages
                                                        for i in _supplied(pk)}))
        except _qg.QuoteGateUnavailable as e:
            raise SystemExit("QUOTE GATE CANNOT RUN: %s" % e)
        qgate = _qg.QuoteGate(spans)
        print("QUOTE GATE: %d facts, %d own-voice spans (%d own-writing pastes), %d non-own "
              "spans skipped, %d ambiguous id prefixes"
              % (qinfo["facts"], qinfo.get("own_spans", 0),
                 qinfo.get("own_writing_pasted_spans", 0),
                 qinfo.get("non_own_spans_skipped", 0), qinfo["ambiguous_prefixes"]),
              flush=True)

    def _qstats():
        return _qg.new_stats(qgate, qinfo) if qgate is not None else None

    def _qfields(st):
        return {"quote_gate": st} if st is not None else {}
    # Refused before any client exists, after the free version-mix check.
    rates = _spend.rates_from_args(a.model, a)
    ri, ro = rates["in"], rates["out"]

    # UP-FRONT ESTIMATE AND CEILING, before any client exists. Layers already on disk are reused
    # and cost nothing. Compose's input is estimated from the layers' expected output plus the
    # contradictions union. Output per call is the measured figure (spend.py); the ceiling, not
    # the estimate, bounds the run.
    global _GUARD
    def _shard_js(pk):
        return _shard_path(a.outdir, pk)

    def _is_done(pk):
        if os.environ.get("BASELAYER_REAUTHOR"):
            return False
        if (os.path.exists(os.path.join(a.outdir, "%s.md" % pk["layer"]))
                and os.path.exists(os.path.join(a.outdir, "%s.json" % pk["layer"]))):
            return True
        return bool(pk.get("shard")) and os.path.exists(_shard_js(pk))

    todo = [pk for pk in packages if not _is_done(pk)]
    lchars = [len(chr(10).join(layer_prompt_parts(pk, a.quote_gate))) for pk in todo]
    l_est, l_worst = _spend.estimate_calls(lchars, _spend.MEASURED_AUTHOR_LAYER_OUT_TOKENS,
                                           rates, lmax)
    cchars = (len(packages) * _spend.MEASURED_AUTHOR_LAYER_OUT_TOKENS * _spend.CHARS_PER_TOKEN
              + sum(len(c.get("tension", "")) + 4 for pk in packages
                    for c in pk.get("contradictions") or []) + 4000)
    compose = a.compose and not a.no_compose
    c_est, c_worst = ((0.0, 0.0) if not compose else
                      _spend.estimate_calls([int(cchars)], _spend.MEASURED_COMPOSE_OUT_TOKENS,
                                            rates, cmax))
    est, est_worst = l_est + c_est, l_worst + c_worst
    print("ESTIMATE: $%.4f (%d layer calls%s, one attempt each); worst $%.4f if every "
          "call stops at max_tokens. A rejected attempt re-sends its whole prompt."
          % (est, len(todo), " + compose" if compose else "", est_worst), flush=True)
    ceiling = _spend.plan_ceiling(est, a.confirm_spend)
    _GUARD = _spend.SpendGuard(rates, ceiling, label="author")
    print("SPEND CEILING: $%.4f, checked before every call and every re-ask" % ceiling,
          flush=True)

    # Set-aside (quarantined) chunks are STATED beside the layers, never inside them (design
    # decision 2026-09-29), written before any call. Read from --db (read-only); without it the
    # manifest says the ledger was not read, so an unknown is never reported as zero. The id
    # carries no clock: it hashes the packages and the gaps, so an unchanged state reproduces
    # it and a changed ledger shows as a different id. Each stamp points at
    # coverage_gaps_<id>.json, which is never overwritten by a different state, because a
    # resumed run reuses an authored layer without rewriting its stamp;
    # coverage_gaps.json is the latest copy.
    import hashlib
    from baselayer import chunk_ledger as _cl
    if a.db:
        _gc = _cl.read_only(a.db)
        try:
            gm = _cl.gaps_manifest(_gc, run_id=None, producer="author_from_package",
                                   output=a.outdir)
        finally:
            _gc.close()
    else:
        gm = _cl.gaps_manifest(None, run_id=None, producer="author_from_package",
                               output=a.outdir)
    gm["packages"] = [{"layer": lay, "input_hash": [(pk.get("stamp") or {}).get("input_hash")
                                                    for pk in parts]} for lay, parts in groups]
    gaps_run_id = hashlib.sha256(json.dumps(
        [gm["packages"], gm["checked"], gm["gaps"]], sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
    gm["run_id"] = gaps_run_id
    gaps_name = "coverage_gaps_%s.json" % gaps_run_id
    _cl.write_manifest(os.path.join(a.outdir, gaps_name), gm)
    _cl.write_manifest(os.path.join(a.outdir, "coverage_gaps.json"), gm)
    gaps_fields = {"coverage_gaps_manifest": gaps_name,
                   "coverage_gaps_count": gm["count"], "coverage_gaps_run_id": gaps_run_id}
    print("COVERAGE GAPS: %s (%s beside the layers, not in them)"
          % ("%d quarantined chunk(s)" % gm["count"] if gm["checked"]
             else "NOT CHECKED, pass --db to read the chunk ledger", gaps_name), flush=True)

    def _write_stamp(name, **fields):
        """<outdir>/<name>.stamp.json beside the artifact it describes. It used to exist only
        as a line on stdout, which is gone the moment the terminal is."""
        st = _tc.artifact_stamp(name if name == "brief" else "layer", code_file=__file__,
                                **({} if name == "brief" else {"layer": name}),
                                model=a.model, turn_contract_version=contract_version,
                                effort=a.effort, rates_per_mtok=[ri, ro],
                                spend_estimate_usd=round(est, 6), spend_ceiling_usd=ceiling,
                                rates_source=rates["source"], rates_as_of=rates["as_of"],
                                **gaps_fields, **fields)
        u = st.get("usage") or {}
        st["cost_usd"] = (u.get("input_tokens", 0) / 1e6 * ri
                          + u.get("output_tokens", 0) / 1e6 * ro)
        path = os.path.join(a.outdir, "%s.stamp.json" % name)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(st, fh, indent=1)
        os.replace(path + ".tmp", path)

    cl = anthropic.Anthropic()
    layers, all_contra, tin, tout = {}, [], 0, 0
    structured = {}
    ev = {}
    for lay, parts in groups:
        if len(parts) > 1:
            # SHARDED LAYER: each shard is its own request with its own citation gate (its
            # `supplied` set is the shard's ids), checkpointed per shard; then concatenated.
            _done = os.path.join(a.outdir, "%s.md" % lay)
            _js = os.path.join(a.outdir, "%s.json" % lay)
            if (os.path.exists(_done) and os.path.exists(_js)
                    and not os.environ.get("BASELAYER_REAUTHOR")):
                layers[lay] = io.open(_done, encoding="utf-8").read()
                structured[lay] = json.load(open(_js, encoding="utf-8"))
                all_contra += [c for pk in parts for c in pk["contradictions"]]
                print("  %-12s already authored, reusing (BASELAYER_REAUTHOR=1 to force)" % lay,
                      flush=True)
                continue
            done_parts, susage, shard_meta = [], {"input_tokens": 0, "output_tokens": 0,
                                                  "attempts": 0}, []
            sq = [] if qgate is not None else None
            for pk in parts:
                sh = pk["shard"]
                sp = _shard_js(pk)
                _Ps = layer_prompt_parts(pk, a.quote_gate)
                reused = os.path.exists(sp) and not os.environ.get("BASELAYER_REAUTHOR")
                if reused:
                    sd = json.load(open(sp, encoding="utf-8"))
                    print("  %-12s shard %d/%d already authored, reusing"
                          % (lay, sh["index"], sh["of"]), flush=True)
                else:
                    lu, qs = {}, _qstats()
                    sd, i, o = call_structured(cl, a.model, chr(10).join(_Ps), LAYER_SCHEMA,
                                               _supplied(pk), maxtok=lmax, effort=a.effort,
                                               usage=lu, quote_gate=qgate, quote_stats=qs)
                    if qs is not None:
                        sq.append(dict(qs, shard=sh["index"]))
                    tin += i; tout += o
                    for k in susage:
                        susage[k] += lu.get(k, 0)
                    # the stamp first: a stop between the two leaves no shard to misread
                    _write_json(sp[:-len(".json")] + ".stamp.json",
                                _shard_stamp(pk, a.model, a.effort, a.quote_gate))
                    _write_json(sp, sd)
                    print("  %-12s shard %d/%d authored: %d claims"
                          % (lay, sh["index"], sh["of"], len(sd.get("claims") or [])),
                          flush=True)
                meta = {"index": sh["index"], "of": sh["of"], "leaf_range": sh["leaf_range"],
                        "prompt_hash": _tc.prompt_hash(chr(10).join(_Ps[:-1])),
                        "input_hash": _tc.json_input_hash(pk),
                        # `usage` in the layer stamp counts this run's calls only
                        **({"reused_from_earlier_run": True} if reused else {})}
                done_parts.append((meta, sd))
                shard_meta.append(meta)
            data = combine_shards(lay, done_parts)
            txt = render_claims(data)
            layers[lay] = txt
            structured[lay] = data
            all_contra += [c for pk in parts for c in pk["contradictions"]]
            open(_done, "w", encoding="utf-8").write(txt)
            json.dump(data, open(_js, "w", encoding="utf-8"), indent=1)
            _write_stamp(lay, prompt_hash=_tc.prompt_hash(chr(10).join(
                             layer_prompt_parts(dict(parts[0], shard=None),
                                                a.quote_gate)[:-1])),
                         input_hash=_tc.json_input_hash([m["input_hash"] for m in shard_meta]),
                         package_stamp_input_hash=(parts[0].get("stamp") or {}).get("input_hash"),
                         shards=shard_meta, max_tokens=lmax, usage=susage,
                         **_qfields({"enabled": True, "per_shard": sq} if sq is not None
                                    else None))
            print("  %-12s authored from %d shards: %d claims, %d chars"
                  % (lay, len(parts), len(data["claims"]), len(txt)), flush=True)
            continue
        pkg = parts[0]
        _P = layer_prompt_parts(pkg, a.quote_gate)
        prompt = chr(10).join(_P)
        # 🚨 THE GATE HAD ~80% FALSE POSITIVES AND THE MODEL WAS BLAMED FOR THEM.
        # `supplied` was built from theme and singularity ids only. The CONTRADICTIONS block is
        # rendered to the model with a_fact_ids and b_fact_ids, and those were never added, so a
        # model citing evidence it was legitimately shown was told it had fabricated.
        # Diagnosed by checking the "fabricated" ids against the database: of 11, NINE were real
        # active facts and FOUR were in the package itself. Only 2 were genuine inventions.
        # 🎯 Guessing 8 hex chars and hitting a real fact is ~1 in 100,000. Nine hits was not the
        # model hallucinating; the check was wrong, and every retry was correcting the author
        # AWAY from valid citations. WHEN A GUARD FIRES CONSTANTLY, SUSPECT THE GUARD.
        # 🚨 PROGRESSIVE CHECKPOINTING. Do not discard good information because new bad
        # information was detected; correct the new bad information and keep moving forward.
        # Authoring used to re-do every completed layer whenever a later one failed: three runs
        # died on predictions and each one re-paid for anchors and core.
        # 🎯 Same principle that made distillation survivable -- leaves checkpoint, so a crash
        # costs a merge and not a day. A layer already written is DONE; load it and move on.
        _done = os.path.join(a.outdir, "%s.md" % lay)
        _js = os.path.join(a.outdir, "%s.json" % lay)
        if os.path.exists(_done) and os.path.exists(_js) and not os.environ.get("BASELAYER_REAUTHOR"):
            layers[lay] = io.open(_done, encoding="utf-8").read()
            structured[lay] = json.load(open(_js, encoding="utf-8"))
            all_contra += pkg["contradictions"]
            print("  %-12s already authored, reusing (BASELAYER_REAUTHOR=1 to force)" % lay,
                  flush=True)
            # The reused layer keeps the stamp of the run that WROTE it; this run did not
            # produce it and must not claim to. A layer from before stamps has none: say so.
            _sp = os.path.join(a.outdir, "%s.stamp.json" % lay)
            if not os.path.exists(_sp):
                print("  %-12s WARNING: reused layer has NO stamp file; its model, effort and "
                      "cost are unrecorded" % lay, flush=True)
            if qgate is not None and not (os.path.exists(_sp) and "quote_gate" in json.load(
                    open(_sp, encoding="utf-8"))):
                print("  %-12s WARNING: reused layer was not quote-checked (--quote-gate is on, "
                      "its stamp has no quote_gate record)" % lay, flush=True)
            continue

        supplied = _supplied(pkg)
        lusage, lq = {}, _qstats()
        data, i, o = call_structured(cl, a.model, prompt, LAYER_SCHEMA, supplied,
                                     maxtok=lmax, effort=a.effort, usage=lusage,
                                     quote_gate=qgate, quote_stats=lq)
        txt = render_claims(data)
        tin += i; tout += o
        layers[lay] = txt
        structured[lay] = data
        all_contra += pkg["contradictions"]
        # 🚨 THE INTERPRETIVE CHAIN USED TO BREAK AT COMPOSE. Compose saw three prose layers and
        # no fact ids, so a composed claim traced to a LAYER and stopped there -- one hop short
        # of the evidence, at exactly the point a reader most wants to ask "where did this come
        # from". The layer-claim-to-composed-brief link must be closed BEFORE compose runs. The
        # chain is fact -> disposition -> theme/singularity -> layer claim -> composed brief, and
        # it was cut at the last arrow.
        ev[lay] = {"verified_singularities": [
                       {"id": s["fact_id"], "text": s["verbatim"]}
                       for s in pkg["singularities_verified"]],
                   # 🚨 EIGHTH CAP, AND IT WAS IN THE CODE WRITTEN TO CLOSE THE CHAIN AT
                   # COMPOSE. themes[:120] of 4,954, claim text cut to 120 chars, ids cut to 8.
                   # The evidence map that exists so a composed claim can be followed back was
                   # itself built from 2% of the evidence.
                   "theme_evidence": [{"claim": t["statement"],
                                       "fact_ids": t.get("fact_ids") or []}
                                      for t in pkg["themes"]]}
        open(os.path.join(a.outdir, "%s.md" % lay), "w", encoding="utf-8").write(txt)
        json.dump(data, open(os.path.join(a.outdir, "%s.json" % lay), "w", encoding="utf-8"),
                  indent=1)
        # prompt_hash covers the fixed instructions (everything but the rendered package); the
        # package itself is the input, hashed separately, so the two can change independently.
        _write_stamp(lay, prompt_hash=_tc.prompt_hash(chr(10).join(_P[:-1])),
                     input_hash=_tc.json_input_hash(pkg),
                     package_stamp_input_hash=(pkg.get("stamp") or {}).get("input_hash"),
                     max_tokens=lmax, usage=lusage, **_qfields(lq))
        print("  %-12s authored: %d claims, %d chars" % (lay, len(data["claims"]), len(txt)), flush=True)

    if not compose:
        print("no brief composed (optional; --compose builds one). cost $%.2f (in=%d out=%d, "
              "%s at $%g/$%g per MTok) -> %s" % (tin / 1e6 * ri + tout / 1e6 * ro, tin, tout,
                                                a.model, ri, ro, a.outdir))
        return
    # COMPOSE, with the contradictions union the layer authors could not see across.
    # 🚨 NINTH CAP: compose saw 200 of ~1,480 contradictions. The channel whose entire purpose is
    # that contradictions are CARRIED AND NEVER RESOLVED was showing 13% of them to the only node
    # that can see across all three layers.
    con = "\n".join("- %s" % c.get("tension", "") for c in all_contra)
    cprompt = (
        "Compose a single unified behavioural specification from the three layers below.\n\n"
        + "\n\n".join("### %s LAYER\n%s" % (k.upper(), v) for k, v in layers.items())
        # 🚨 COMPOSE WAS DESTROYING THE CONTRADICTIONS CHANNEL. Measured on a specification built
        # from a 37,839-fact corpus: the three layers carried 40 claims marked CONTESTED and the
        # composed brief carried ZERO. A downstream reader got 40 flagged tensions as settled
        # truth -- the layers' most honest property, destroyed at the last hop, which is the
        # exact failure this architecture exists to prevent. The contradictions union was already passed; the per-claim CONTESTED
        # markings were not, so compose had no way to know which claims were contested.
        + "\n\n### CLAIMS THE LAYERS MARKED CONTESTED (%d)\n" % sum(
            1 for d in structured.values() for c in (d.get("claims") or []) if c.get("contested"))
        + "\U0001F6A8 EVERY CLAIM BELOW IS MARKED CONTESTED BY THE LAYER THAT WROTE IT: the "
          "evidence disagrees with itself there. YOU MUST CARRY THAT MARKING FORWARD. Write "
          "(CONTESTED) beside any claim you carry that appears here. A contested claim presented "
          "as settled is the worst output this pipeline can produce.\n"
        + chr(10).join("- [%s %s] %s" % (k.upper(), c["id"], c["statement"][:150])
                       for k, d in structured.items()
                       for c in (d.get("claims") or []) if c.get("contested"))
        + "\n\n### CONTRADICTIONS CARRIED FROM THE EVIDENCE (%d)\n" % len(all_contra)
        + "🚨 The three layers above were authored BLIND TO EACH OTHER, so you are the only "
          "point in this pipeline that can see across all three. These tensions were found in "
          "the source facts and deliberately not resolved by any layer. Where a tension shows "
          "up in more than one layer, say so. DO NOT smooth them into coherence: the gap "
          "between what this person believes and what they do is a finding, not a defect.\n\n"
        + con)
    layer_ids = set()
    for lay_txt in layers.values():
        layer_ids |= {m for m in __import__("re").findall(r"[0-9a-f]{8}", lay_txt)}
    busage = {}
    bdata, i, o = call_structured(cl, a.model, cprompt, BRIEF_SCHEMA, layer_ids, maxtok=cmax,
                                  tool_name="emit_brief", effort=a.effort, usage=busage)
    tin += i; tout += o
    txt = render_brief(bdata)
    open(os.path.join(a.outdir, "brief.md"), "w", encoding="utf-8").write(txt)
    # Compose's instructions are interleaved with its inputs, so its prompt_hash covers the FULL
    # prompt sent; the input hash covers the structured layers and the contradictions union.
    _write_stamp("brief", prompt_hash=_tc.prompt_hash(cprompt),
                 prompt_hash_scope="full_prompt",
                 input_hash=_tc.json_input_hash({"layers": structured, "contradictions": all_contra}),
                 max_tokens=cmax, usage=busage)
    print("  compose: %d sections, %d contradictions carried, %d chars"
          % (len(bdata.get("sections") or []), len(bdata.get("carried_contradictions") or []), len(txt)))
    print("cost $%.2f (in=%d out=%d, %s at $%g/$%g per MTok) -> %s"
          % (tin / 1e6 * ri + tout / 1e6 * ro, tin, tout, a.model, ri, ro, a.outdir))


def main():
    """Run, then clear the module's spend guard however the run ends: the guard carries this
    run's ceiling and measured spend, and must not constrain a later caller in-process."""
    global _GUARD
    try:
        return _main()
    finally:
        _GUARD = None


if __name__ == "__main__":
    main()
