#!/usr/bin/env python3
"""
Tests for model_advisor.py. Runs the hook as a subprocess, the way Claude Code
does, with HOME and the state dir in a temp dir.

    python -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import tempfile
import importlib.util
import unittest

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "model_advisor.py")

PLAN = "Plan the design for the new export pipeline and review the trade-offs"
IMPLEMENT = "Implement the export button and add a test for it"
RENAME = "Rename the helper module and bump the version everywhere"


class ModelAdvisorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        os.makedirs(os.path.join(self.home, ".claude"))
        self.settings({"model": "opus", "modelSettings": {"claude-opus-5-5": {"effortLevel": "medium"}}})

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, value):
        with open(os.path.join(self.home, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump(value, f)

    def run_hook(self, event, session="s1", env=None, **fields):
        payload = {"session_id": session, "transcript_path": "", "cwd": self.home,
                   "hook_event_name": event, **fields}
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("CLAUDE_PID", "CLAUDE_AUTOPILOT", "MODEL_ADVISOR")}
        clean.update(HOME=self.home, USERPROFILE=self.home,
                     MODEL_ADVISOR_STATE_DIR=os.path.join(self.home, "state"), **(env or {}))
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True,
                              text=True, encoding="utf-8", env=clean, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        out = proc.stdout.strip()
        return json.loads(out) if out else None

    def start(self, model="claude-opus-5-5", **kw):
        self.assertIsNone(self.run_hook("SessionStart", source="startup", model=model, **kw))

    def prompt(self, text, **kw):
        return self.run_hook("UserPromptSubmit", prompt=text, **kw)

    def test_first_prompt_two_tiers_off_is_blocked(self):
        self.start(model="claude-haiku-5-5")
        out = self.prompt(PLAN)
        self.assertEqual(out["decision"], "block")
        self.assertIn("/model fable then /effort xhigh", out["reason"])
        self.assertIn("session is on haiku", out["reason"])

    def test_resending_goes_through_without_a_second_warning(self):
        self.start(model="claude-haiku-5-5")
        self.assertEqual(self.prompt(PLAN)["decision"], "block")
        self.assertIsNone(self.prompt(PLAN))

    def test_only_one_block_per_session(self):
        self.start(model="claude-haiku-5-5")
        self.assertEqual(self.prompt(PLAN)["decision"], "block")
        out = self.prompt("Implement the export button and add a test for it")
        self.assertNotIn("decision", out or {})

    def test_one_tier_off_is_a_note_not_a_block(self):
        self.start()
        out = self.prompt(PLAN)
        self.assertNotIn("decision", out)
        self.assertEqual(out["systemMessage"],
                         "Model advisor: fable at xhigh may suit this better than opus at medium "
                         "(/model fable then /effort xhigh).")

    def test_later_prompts_never_block(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt(RENAME))
        out = self.prompt(PLAN)
        self.assertNotIn("decision", out)
        self.assertIn("systemMessage", out)

    def test_each_suggestion_is_noted_once_per_session(self):
        self.start()
        self.assertIsNotNone(self.prompt(IMPLEMENT))
        self.assertIsNone(self.prompt("Now implement the import button and fix its test"))

    def test_silent_when_model_and_effort_match(self):
        self.start(model="claude-fable-5-2")
        self.run_hook("Stop", effort={"level": "xhigh"})
        self.assertIsNone(self.prompt(PLAN))

    def test_effort_only_mismatch_is_a_note(self):
        self.start(model="claude-fable-5-2")
        self.run_hook("Stop", effort={"level": "high"})
        out = self.prompt(PLAN)
        self.assertEqual(out["systemMessage"],
                         "Model advisor: fable at xhigh may suit this better than fable at high (/effort xhigh).")

    def test_model_switch_updates_the_current_model(self):
        self.start(model="claude-haiku-5-5")
        self.run_hook("PostModelSwitch", from_model="claude-haiku-5-5", to_model="claude-fable-5-2")
        self.run_hook("Stop", effort={"level": "xhigh"})
        self.assertIsNone(self.prompt(PLAN))

    def test_effort_seen_at_stop_is_used(self):
        self.start(model="claude-fable-5-2")
        self.run_hook("Stop", effort={"level": "xhigh"})
        self.assertIsNone(self.prompt("/clear"))  # skipped, not advised
        self.assertIsNone(self.prompt(PLAN))

    def test_silent_when_the_model_is_unknown(self):
        self.assertIsNone(self.prompt(PLAN))

    def test_clear_keeps_the_process_model_and_effort(self):
        pid = {"CLAUDE_PID": "4242"}
        self.start(model="claude-fable-5-2", env=pid)
        self.run_hook("Stop", effort={"level": "xhigh"}, env=pid)
        self.run_hook("SessionStart", session="s2", source="clear", env=pid)
        self.assertIsNone(self.prompt(PLAN, session="s2", env=pid))
        out = self.prompt(IMPLEMENT, session="s2", env=pid)
        self.assertIn("than fable at xhigh", out["systemMessage"])

    def test_processes_keep_separate_models(self):
        self.start(model="claude-fable-5-2", env={"CLAUDE_PID": "1"})
        self.run_hook("SessionStart", session="s2", source="startup", model="claude-opus-5-5", env={"CLAUDE_PID": "2"})
        self.run_hook("SessionStart", session="s3", source="clear", env={"CLAUDE_PID": "1"})
        self.assertIn("on fable", self.prompt(IMPLEMENT, session="s3", env={"CLAUDE_PID": "1"})["reason"])

    def test_a_new_process_does_not_inherit_a_reused_pid(self):
        pid = {"CLAUDE_PID": "4242"}
        self.start(model="claude-haiku-5-5", env=pid)
        self.run_hook("SessionStart", session="s2", source="startup", env=pid)
        self.assertIsNone(self.prompt(PLAN, session="s2", env=pid))

    def test_a_resumed_process_does_not_inherit_a_reused_pid(self):
        pid = {"CLAUDE_PID": "4242"}
        self.start(model="claude-haiku-5-5", env=pid)
        self.run_hook("Stop", effort={"level": "low"}, env=pid)
        self.run_hook("SessionStart", session="s2", source="resume", model="claude-opus-5-5", env=pid)
        self.assertIn("than opus at medium", self.prompt(PLAN, session="s2", env=pid)["systemMessage"])

    def test_resuming_inside_a_process_keeps_its_model(self):
        pid = {"CLAUDE_PID": "4242"}
        self.start(model="claude-haiku-5-5", env=pid)
        self.run_hook("SessionStart", session="s2", source="resume", env=pid)
        self.assertEqual(self.prompt(PLAN, session="s2", env=pid)["decision"], "block")

    def test_a_process_in_use_is_not_pruned(self):
        self.start(model="claude-haiku-5-5")
        self.run_hook("Stop", effort={"level": "high"})
        os.utime(os.path.join(self.home, "state", "s1.process.json"), (0, 0))
        self.run_hook("Stop", effort={"level": "high"})
        self.run_hook("SessionStart", session="s2", source="startup", model="claude-opus-5-5")
        self.assertEqual(self.prompt(PLAN)["decision"], "block")

    def test_task_notifications_are_ignored(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt("<task-notification>\n<summary>Plan review done, design reviewed</summary>\n"
                                      "</task-notification>"))
        self.assertEqual(self.prompt(PLAN)["decision"], "block")

    def test_pasted_and_typed_pickups_are_judged_by_their_task(self):
        pickup = "/pickup " + PLAN
        pasted = '\n\n<pasted_content id="4cbb">\n%s\n</pasted_content id="4cbb">\n' % pickup
        for session, text in (("typed", pickup), ("pasted", pasted), ("newline", "/pickup\n" + PLAN),
                              ("path", "/pickup /c/dev/app/notes.md: " + PLAN)):
            with self.subTest(session):
                self.start(model="claude-haiku-5-5", session=session)
                self.assertIn("/model fable", self.prompt(text, session=session)["reason"])

    def test_a_pasted_slash_command_is_ignored(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt('<pasted_content id="1">\n/land %s\n</pasted_content id="1">' % PLAN))

    def test_the_first_named_workflow_beats_keyword_counts(self):
        self.start(model="claude-haiku-5-5")
        out = self.prompt("Continue docs/plans/design.md subagent-driven; review the plan, then superpowers:brainstorming")
        self.assertIn("sonnet at high", out["systemMessage"])
        self.start(model="claude-sonnet-5-5")
        out = self.prompt("Use superpowers:brainstorming to settle what to build, add, test and fix")
        self.assertIn("fable at xhigh", out["reason"])

    def test_downgrade_is_suggested_too(self):
        self.start(model="claude-fable-5-2")
        out = self.prompt(RENAME)
        self.assertEqual(out["decision"], "block")
        self.assertIn("/model haiku", out["reason"])
        self.assertNotIn("/effort", out["reason"])

    def test_most_hits_wins(self):
        self.start(model="claude-sonnet-5-5")
        out = self.prompt("Fix the race and the deadlock in the upload queue worker")
        self.assertIn("opus at xhigh", out["systemMessage"])

    def test_cheaper_tier_wins_a_tie(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt("Fix the typo in the plan doc"))

    def test_inflected_words_match(self):
        self.start(model="claude-fable-5-2")
        out = self.prompt("Renaming the helpers and the renamed modules everywhere")
        self.assertIn("/model haiku", out["reason"])

    def test_no_effort_step_when_already_at_that_level(self):
        self.start(model="claude-opus-5-5")
        self.run_hook("Stop", effort={"level": "high"})
        out = self.prompt(IMPLEMENT)
        self.assertIn("(/model sonnet).", out["systemMessage"])

    def test_model_switch_drops_the_old_models_effort(self):
        self.settings({"modelSettings": {"claude-sonnet-5-5": {"effortLevel": "high"}}})
        self.start(model="claude-opus-5-5")
        self.run_hook("Stop", effort={"level": "xhigh"})
        self.run_hook("PostModelSwitch", to_model="claude-sonnet-5-5")
        self.assertIsNone(self.prompt(IMPLEMENT))

    def test_silent_cases(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt("/review 30"))
        self.assertIsNone(self.prompt("plan it"))
        self.assertIsNone(self.prompt("Thanks, that all looks good to me"))
        self.assertIsNone(self.prompt(PLAN, agent_id="a1"))
        self.assertIsNone(self.prompt(PLAN, env={"CLAUDE_AUTOPILOT": "1"}))
        self.assertIsNone(self.prompt(PLAN, env={"MODEL_ADVISOR": "off"}))

    def test_clear_starts_a_fresh_first_prompt(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt(RENAME))
        self.run_hook("SessionStart", source="clear")
        self.assertEqual(self.prompt(PLAN)["decision"], "block")

    def test_garbage_input_is_silent(self):
        proc = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True,
                              env=dict(os.environ, MODEL_ADVISOR_STATE_DIR=os.path.join(self.home, "state")))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_one_stray_keyword_only_earns_a_note(self):
        self.start(model="claude-haiku-5-5")
        out = self.prompt("Can you look over the design of this function")
        self.assertNotIn("decision", out)

    def test_skipped_prompts_do_not_use_up_the_first_prompt(self):
        self.start(model="claude-haiku-5-5")
        self.assertIsNone(self.prompt("hi"))
        self.assertIsNone(self.prompt("/status"))
        self.assertEqual(self.prompt(PLAN)["decision"], "block")

    def test_doubled_consonants_match(self):
        self.start(model="claude-haiku-5-5")
        out = self.prompt("Help me with debugging the hang, I debugged it twice already")
        self.assertIn("/model opus", out["reason"])


class TierTableTest(unittest.TestCase):
    def test_rules_file_has_one_row_per_family_cheapest_first(self):
        spec = importlib.util.spec_from_file_location("model_advisor", HOOK)
        advisor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(advisor)
        tiers = advisor.load_tiers()
        self.assertEqual([t[0] for t in tiers], list(advisor.FAMILIES))
        self.assertEqual([t[1] for t in tiers], [None, "high", "xhigh", "xhigh"])
        self.assertTrue(tiers[0][2].search("renaming the module"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
