#!/usr/bin/env python3
"""
Model advisor hook (UserPromptSubmit, plus SessionStart, PostModelSwitch and
Stop to track the session's model and effort).

Before Claude starts on a prompt, this sorts the prompt into a tier by keyword
and, when the tier's model or effort differs from the session's, tells the owner
which one to switch to. A hook can't switch the model; the owner does, with
/model and /effort.

The tiers and their keywords are the table in rules/model-tiers.md: planning,
design and review go to Fable at xhigh; risky or tangled work (debugging,
migrations, refactors) to Opus at xhigh; implementation to Sonnet at high;
mechanical sweeps (renames, typos, bumps) to Haiku.

How it speaks:
- Block: only on the session's first prompt, and only when the suggested model
  is two or more tiers from the current one on at least two keyword hits, and
  at most once per session.
  The block message names the switch; resending the prompt lets it through on
  the current model.
- Note: otherwise, a one-line systemMessage, once per session for each
  suggestion. Switching mid-session re-sends the whole context to the new
  model, so later prompts never block.

UserPromptSubmit input carries no model, so the model comes from SessionStart's
`model` and PostModelSwitch's `to_model`, kept in a per-session state file, else
`model` in ~/.claude/settings.json. Effort comes from the input's `effort`,
the level the last Stop saw (cleared by a model switch), $CLAUDE_EFFORT, else
the settings file.

Silent in subagents, in autopilot runs (CLAUDE_AUTOPILOT=1), for slash commands
and very short prompts (which don't count toward the first prompt), when MODEL_ADVISOR=off, and on any error. State lives
in ~/.claude/state/model-advisor/ (override with MODEL_ADVISOR_STATE_DIR).

Tests: python -m unittest discover -s tests (from the repo root)
"""

import json
import os
import re
import sys
import time

FAMILIES = ("haiku", "sonnet", "opus", "fable")   # cheapest to strongest
BLOCK_GAP = 2           # tiers apart before the first prompt is blocked
BLOCK_HITS = 2          # keyword hits needed to block; one stray word only earns a note
MIN_WORDS = 4
STATE_TTL = 14 * 24 * 3600

# The tier table lives in rules/model-tiers.md, beside this hook's folder.
TIERS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "rules", "model-tiers.md")
SUFFIX = r"(?:e|es|s|d|ed|ing)?"


def keyword_pattern(words):
    """One regex for a cell of comma-separated keywords. A final e is optional, so
    "rename" also matches "renaming", and a final consonant may double, so "debug"
    matches "debugging"; the other inflections come from SUFFIX."""
    stems = []
    for word in (w.strip().lower() for w in words.split(",") if w.strip()):
        if word.endswith("e"):
            stems.append(re.escape(word[:-1]))
        elif word[-1] not in "aeiouy":
            stems.append("%s%s?" % (re.escape(word), re.escape(word[-1])))
        else:
            stems.append(re.escape(word))
    return re.compile(r"\b(?:%s)%s\b" % ("|".join(stems), SUFFIX), re.I)


def load_tiers(path=TIERS_FILE):
    """[(family, effort or None, pattern)] from the table rows, cheapest first."""
    tiers = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) == 4 and cells[0].lower() in FAMILIES and cells[3]:
                tiers.append((cells[0].lower(), cells[1].lower() or None, keyword_pattern(cells[3])))
    return tiers


def state_dir():
    return os.environ.get("MODEL_ADVISOR_STATE_DIR") or os.path.join(
        os.path.expanduser("~"), ".claude", "state", "model-advisor")


def state_path(session):
    return os.path.join(state_dir(), re.sub(r"[^\w.-]", "_", session) + ".json")


def load_state(session):
    try:
        with open(state_path(session), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(session, state):
    """Write a temp file and rename it over the state, so a concurrent read never sees half."""
    os.makedirs(state_dir(), exist_ok=True)
    path = state_path(session)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def prune():
    cutoff = time.time() - STATE_TTL
    for name in os.listdir(state_dir()):
        path = os.path.join(state_dir(), name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


def user_settings():
    path = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def version(model_id):
    return tuple(int(n) for n in re.findall(r"\d+", model_id))


def family(model):
    model = (model or "").lower()
    return next((f for f in FAMILIES if f in model), None)


def settings_effort(settings, model):
    """effortLevel for `model` from modelSettings, else the global one. The longest key inside
    the model id wins; an alias such as `opus` takes its family's newest key."""
    per_model = settings.get("modelSettings") or {}
    keys = sorted((k for k in per_model if model and k in model), key=len, reverse=True)
    if not keys and family(model):
        keys = sorted((k for k in per_model if family(k) == family(model)), key=version, reverse=True)
    for key in keys:
        level = (per_model[key] or {}).get("effortLevel")
        if level:
            return level
    return settings.get("effortLevel")


def classify(prompt):
    """(family, effort, hits) for the tier with the most keyword hits, or None. A tie goes
    to the cheaper tier, so a passing "plan" or "review" doesn't escalate a small task."""
    best = None
    for fam, effort, pattern in load_tiers():
        hits = len(pattern.findall(prompt))
        if hits > (best[2] if best else 0):
            best = (fam, effort, hits)
    return best


def current(data, state, settings):
    model = state.get("model") or os.environ.get("ANTHROPIC_MODEL") or settings.get("model")
    effort = ((data.get("effort") or {}).get("level") or state.get("effort")
              or os.environ.get("CLAUDE_EFFORT") or settings_effort(settings, model))
    return model, effort


def advise(data, state):
    prompt = (data.get("prompt") or "").strip()
    if prompt.startswith("/") or len(prompt.split()) < MIN_WORDS:
        return None
    state["prompts"] = state.get("prompts", 0) + 1
    suggestion = classify(prompt)
    model, effort = current(data, state, user_settings())
    have = family(model)
    if not suggestion or not have:
        return None
    want, want_effort, hits = suggestion
    model_differs = want != have
    effort_differs = bool(want_effort and effort and want_effort != effort)
    if not model_differs and not effort_differs:
        return None

    steps = []
    if model_differs:
        steps.append(f"/model {want}")
    if want_effort and want_effort != effort:
        steps.append(f"/effort {want_effort}")
    now = f"{have}" + (f" at {effort}" if effort else "")
    target = f"{want}" + (f" at {want_effort}" if want_effort else "")
    switch = " then ".join(steps)

    noted = state.setdefault("noted", [])
    if target in noted:
        return None
    noted.append(target)
    gap = abs(FAMILIES.index(want) - FAMILIES.index(have))
    if state["prompts"] == 1 and gap >= BLOCK_GAP and hits >= BLOCK_HITS and not state.get("blocked"):
        state["blocked"] = True
        state["prompts"] = 0   # the resend is still the session's first prompt
        return {"decision": "block", "reason": (
            f"Model advisor: this looks like {target} work, and the session is on {now}. "
            f"Run {switch}, then resend the prompt (Up arrow). "
            f"Resend it as is to stay on {have}.")}
    return {"systemMessage": f"Model advisor: {target} may suit this better than {now} ({switch})."}


def main():
    if os.environ.get("MODEL_ADVISOR", "").lower() == "off" or os.environ.get("CLAUDE_AUTOPILOT") == "1":
        return
    data = json.loads(sys.stdin.buffer.read())
    session = data.get("session_id")
    if not session or data.get("agent_id"):
        return
    event = data.get("hook_event_name")
    state = load_state(session)

    if event == "SessionStart":
        if data.get("source") in ("startup", "clear"):
            state = {}
        if data.get("model"):
            state["model"] = data["model"]
    elif event == "PostModelSwitch":
        if data.get("to_model"):
            state["model"] = data["to_model"]
            state.pop("effort", None)   # the new model's own effort applies until the next Stop
    elif event == "Stop":
        level = (data.get("effort") or {}).get("level")
        if not level or level == state.get("effort"):
            return
        state["effort"] = level
    elif event == "UserPromptSubmit":
        out = advise(data, state)
        if out:
            print(json.dumps(out))
            sys.stdout.flush()
    else:
        return

    save_state(session, state)
    if event == "SessionStart":
        prune()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # never hold up a prompt over advice
