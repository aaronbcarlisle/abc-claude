#!/usr/bin/env python3
"""
Model advisor hook (UserPromptSubmit, plus SessionStart, PostModelSwitch and
Stop to track the session's model and effort).

Before Claude starts on a prompt, this sorts the prompt into a tier by keyword
and, when the tier's model or effort differs from the session's, tells the owner
which one to switch to. A hook can't switch the model; the owner does, with
/model and /effort.

Tiers (from the slice-loop agent roster in ffxiv-raid-planner): planning,
design and review go to Fable at xhigh; risky or tangled work (debugging,
migrations, refactors) to Opus at xhigh; implementation to Sonnet at high;
mechanical sweeps (renames, typos, bumps) to Haiku.

How it speaks:
- Block: only on the session's first prompt, and only when the suggested model
  is two or more tiers from the current one. The block message names the
  switch; resending the same prompt unchanged lets it through on the current
  model.
- Note: otherwise, a one-line systemMessage, once per session for each
  suggestion. Switching mid-session re-sends the whole context to the new
  model, so later prompts never block.

UserPromptSubmit input carries no model, so the model comes from SessionStart's
`model` and PostModelSwitch's `to_model`, kept in a per-session state file, else
`model` in ~/.claude/settings.json. Effort comes from the input's `effort`,
$CLAUDE_EFFORT, the level the last Stop saw, else the settings file.

Silent in subagents, in autopilot runs (CLAUDE_AUTOPILOT), for slash commands
and very short prompts, when MODEL_ADVISOR=off, and on any error. State lives
in ~/.claude/state/model-advisor/ (override with MODEL_ADVISOR_STATE_DIR).

Tests: python -m unittest discover -s tests (from the repo root)
"""

import hashlib
import json
import os
import re
import sys
import time

FAMILIES = ("haiku", "sonnet", "opus", "fable")   # cheapest to strongest
EFFORTS = ("low", "medium", "high", "xhigh", "max")
BLOCK_GAP = 2           # tiers apart before the first prompt is blocked
MIN_WORDS = 4
STATE_TTL = 14 * 24 * 3600

# (family, effort, pattern). On a tie in match count the later, stronger tier wins.
TIERS = (
    ("haiku", None, r"rename|typos?|reformat|bump|sort imports|replace all|find all|list all|"
                    r"move (?:the )?files?"),
    ("sonnet", "high", r"implement|add|build|fix|write|create|wire|hook up|update|change|tests?"),
    ("opus", "xhigh", r"debug|race|deadlock|leak|concurrency|migrat\w*|refactor\w*|rewrite|port|"
                      r"optimi[sz]e|performance|flaky|crash\w*|intermittent"),
    ("fable", "xhigh", r"plan|planning|design|architect\w*|brainstorm|spec|review|audit|assess|"
                       r"evaluate|compare|trade-?offs?|strategy|investigate|root cause|"
                       r"why does|how should|should we|approach"),
)
PATTERNS = [(family, effort, re.compile(r"\b(?:%s)\b" % rx, re.I)) for family, effort, rx in TIERS]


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
    os.makedirs(state_dir(), exist_ok=True)
    with open(state_path(session), "w", encoding="utf-8") as f:
        json.dump(state, f)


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


def family(model):
    model = (model or "").lower()
    return next((f for f in FAMILIES if f in model), None)


def settings_effort(settings, model):
    """effortLevel for `model` from modelSettings, else the global one. The longest key inside
    the model id wins; an alias such as `opus` takes its family's newest key."""
    per_model = settings.get("modelSettings") or {}
    keys = sorted((k for k in per_model if model and k in model), key=len, reverse=True)
    if not keys and family(model):
        keys = sorted((k for k in per_model if family(k) == family(model)), reverse=True)
    for key in keys:
        level = (per_model[key] or {}).get("effortLevel")
        if level:
            return level
    return settings.get("effortLevel")


def classify(prompt):
    """(family, effort) for the tier with the most keyword hits, or None."""
    best, best_hits = None, 0
    for fam, effort, pattern in PATTERNS:
        hits = len(pattern.findall(prompt))
        if hits and hits >= best_hits:
            best, best_hits = (fam, effort), hits
    return best


def current(data, state, settings):
    model = state.get("model") or os.environ.get("ANTHROPIC_MODEL") or settings.get("model")
    effort = ((data.get("effort") or {}).get("level") or os.environ.get("CLAUDE_EFFORT")
              or state.get("effort") or settings_effort(settings, model))
    return model, effort


def advise(data, state):
    prompt = (data.get("prompt") or "").strip()
    state["prompts"] = state.get("prompts", 0) + 1
    if prompt.startswith("/") or len(prompt.split()) < MIN_WORDS:
        return None
    suggestion = classify(prompt)
    model, effort = current(data, state, user_settings())
    have = family(model)
    if not suggestion or not have:
        return None
    want, want_effort = suggestion
    model_differs = want != have
    effort_differs = bool(want_effort and effort and want_effort != effort)
    if not model_differs and not effort_differs:
        return None

    steps = []
    if model_differs:
        steps.append(f"/model {want}")
    if want_effort:
        steps.append(f"/effort {want_effort}")
    now = f"{have}" + (f" at {effort}" if effort else "")
    target = f"{want}" + (f" at {want_effort}" if want_effort else "")
    switch = " then ".join(steps)

    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    gap = abs(FAMILIES.index(want) - FAMILIES.index(have))
    if state["prompts"] == 1 and gap >= BLOCK_GAP and state.get("blocked") != digest:
        state["blocked"] = digest
        state["prompts"] = 0   # the resend is still the session's first prompt
        return {"decision": "block", "reason": (
            f"Model advisor: this looks like {target} work, and the session is on {now}. "
            f"Run {switch}, then resend the prompt (Up arrow). "
            f"Resend it unchanged to stay on {have}.")}

    noted = state.setdefault("noted", [])
    if target in noted:
        return None
    noted.append(target)
    return {"systemMessage": f"Model advisor: {target} may suit this better than {now} ({switch})."}


def main():
    if os.environ.get("MODEL_ADVISOR", "").lower() == "off" or os.environ.get("CLAUDE_AUTOPILOT"):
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
