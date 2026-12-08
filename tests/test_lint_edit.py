#!/usr/bin/env python3
"""
Tests for lint_edit.py: after an Edit or Write it runs the repo's linter on the
edited file and feeds findings back, and stays quiet when the repo has no linter
config or the tool isn't installed.

    python -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stubs import git, git_env, install_stub  # noqa: E402

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lint_edit.py")

# A fake linter: prints a finding and fails when the file contains "BAD", and
# records its arguments so tests can check what was run.
FAKE_LINTER = """\
import os, sys
with open(os.environ["LINT_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
path = sys.argv[-1]
with open(path, encoding="utf-8") as f:
    bad = "BAD" in f.read()
if bad:
    print("%s:1:1: warning: BLE001 blind except" % path)
sys.exit(int(bad and os.environ.get("LINT_EXIT_ON_FINDING", "1") == "1"))
"""


class LintEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        self.log = os.path.join(self.tmp.name, "lint.log")
        bin_dir = os.path.join(self.tmp.name, "bin")
        script = os.path.join(self.tmp.name, "fake_linter.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FAKE_LINTER)
        install_stub(bin_dir, "ruff", script)
        install_stub(bin_dir, "clang-tidy", script)
        self.env = git_env(self.tmp.name, PATH=bin_dir + os.pathsep + os.environ["PATH"], LINT_LOG=self.log)
        git(self.repo, self.env, "init", "-q")

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def run_hook(self, path, **env):
        payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": path}})
        proc = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, encoding="utf-8",
                              timeout=60, env=dict(self.env, **env))
        return proc.returncode, proc.stderr

    def ran(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_ruff_finding_is_fed_back(self):
        self.put("pyproject.toml", "[tool.ruff.lint]\nextend-select = [\"BLE\"]\n")
        path = self.put("pkg/a.py", "BAD\n")
        code, err = self.run_hook(path)
        self.assertEqual(code, 2)
        self.assertIn("BLE001", err)
        self.assertIn("a.py", err)

    def test_clean_python_file_passes(self):
        self.put("ruff.toml", "")
        code, err = self.run_hook(self.put("a.py", "x = 1\n"))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(self.ran()), 1)

    def test_python_repo_without_ruff_config_is_skipped(self):
        self.put("pyproject.toml", "[project]\nname = \"x\"\n")
        code, _ = self.run_hook(self.put("a.py", "BAD\n"))
        self.assertEqual(code, 0)
        self.assertEqual(self.ran(), [])

    def test_clang_tidy_warning_is_fed_back_even_with_exit_0(self):
        self.put(".clang-tidy", "Checks: performance-*\n")
        self.put("build/compile_commands.json", "[]\n")
        path = self.put("Source/a.cpp", "BAD\n")
        code, err = self.run_hook(path, LINT_EXIT_ON_FINDING="0")
        self.assertEqual(code, 2)
        self.assertIn("warning:", err)
        self.assertIn("-p %s" % os.path.join(os.path.realpath(self.repo), "build"),
                      self.ran()[0].replace(self.repo, os.path.realpath(self.repo)))

    def test_cpp_without_compile_database_is_skipped(self):
        self.put(".clang-tidy", "Checks: performance-*\n")
        code, _ = self.run_hook(self.put("a.h", "BAD\n"))
        self.assertEqual(code, 0)
        self.assertEqual(self.ran(), [])

    def test_other_file_types_are_skipped(self):
        self.put("ruff.toml", "")
        code, _ = self.run_hook(self.put("notes.md", "BAD\n"))
        self.assertEqual(code, 0)
        self.assertEqual(self.ran(), [])

    def test_file_outside_a_repo_is_skipped(self):
        outside = os.path.join(self.tmp.name, "loose.py")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("BAD\n")
        code, _ = self.run_hook(outside)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
