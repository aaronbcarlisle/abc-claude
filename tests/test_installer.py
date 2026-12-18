"""Installer scenario suite: every scenario runs against install.sh (Git Bash on
Windows, sh elsewhere) and against install.ps1 under Windows PowerShell 5.1 and
pwsh on Windows. Missing interpreters are skipped. No network, no real ~/.claude.
"""

import json
import os
import re
import subprocess
import unittest

import installer_harness as h


def store_aliases(sandbox):
    """python and python3 in bin/ that fail like the Microsoft Store's aliases on a Windows without Python."""
    for name in ("python", "python3"):
        h.ft.write_stub(sandbox.bin, name, "exit 49", "exit /b 9009")


class InstallerScenarios:
    INTERP = None

    def setUp(self):
        if h.interpreter_command(self.INTERP) is None:
            self.skipTest(self.INTERP + " is not available here")
        self.sb = h.Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.sb.make_remote()

    def install(self, *args, **kwargs):
        return self.sb.run(self.INTERP, *args, **kwargs)

    def assertOk(self, result):
        self.assertEqual(result.returncode, 0, result)

    def target_git(self, *args):
        return h.git("-C", str(self.sb.target), *args).strip()

    # --- task 4: skeleton ---------------------------------------------------
    def test_unknown_flag_exits_1(self):
        result = self.install("--bogus")
        self.assertEqual(result.returncode, 1, result)
        self.assertFalse(self.sb.target.exists())

    def test_help_flag_prints_usage_and_exits_0(self):
        result = self.install("--help")
        self.assertOk(result)
        self.assertIn("Usage: ", result.output)
        self.assertFalse(self.sb.target.exists())

    def test_reports_source_and_target(self):
        result = self.install("--yes")
        self.assertIn("[abc-claude] Installing from " + str(self.sb.remote) + ".", result.output)
        self.assertIn("[abc-claude] Target: ", result.output)
        self.assertNotIn("CLAUDE_CONFIG_DIR is", result.output)

    def test_warns_when_config_dir_is_not_home_claude(self):
        other = self.sb.root / "elsewhere"
        result = self.install("--yes", env=self.sb.env(CLAUDE_CONFIG_DIR=other))
        self.assertIn("the tracked settings.json commands assume ~/.claude", result.output)

    # --- task 5: bootstrap --------------------------------------------------
    def test_fresh_clone(self):
        result = self.install("--yes")
        self.assertOk(result)
        for rel in ("settings.json", "CLAUDE.md", "rules/dev-tooling.md", "install.sh", "templates/local.md"):
            self.assertTrue((self.sb.target / rel).is_file(), rel)
        self.assertEqual(self.target_git("config", "--get", "remote.origin.url"), str(self.sb.remote))
        self.assertEqual(self.target_git("config", "--get", "core.autocrlf"), "false")
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "HEAD"), "master")
        self.assertEqual(self.target_git("status", "--porcelain"), "")
        self.assertIn("Cloning into", result.output)

    def test_rerun_on_clean_repo_is_a_no_op(self):
        self.assertOk(self.install("--yes"))
        head = self.target_git("rev-parse", "HEAD")
        before = h.snapshot(self.sb.target)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertEqual(self.target_git("rev-parse", "HEAD"), head)
        self.assertEqual(h.backups(self.sb.target), [])
        after = h.snapshot(self.sb.target)
        worktree = lambda snap: {k: v for k, v in snap.items() if not k.startswith(".git/")}
        self.assertEqual(worktree(after), worktree(before))
        self.assertIn("is an abc-claude checkout - updating it", result.output)

    def test_rerun_pulls_new_commits(self):
        self.assertOk(self.install("--yes"))
        self.sb.push_change({"CLAUDE.md": "# Updated rules\n"})
        self.assertOk(self.install("--yes"))
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Updated rules\n")

    def test_rerun_with_local_edits_skips_pull(self):
        self.assertOk(self.install("--yes"))
        head = self.target_git("rev-parse", "HEAD")
        (self.sb.target / "CLAUDE.md").write_bytes(b"# My local edit\n")
        self.sb.push_change({"rules/dev-tooling.md": "# Upstream change\n"})
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("have local changes - skipping the pull", result.output)
        self.assertEqual(self.target_git("rev-parse", "HEAD"), head)
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# My local edit\n")

    def test_rerun_with_a_local_commit_leaves_it_without_force(self):
        self.assertOk(self.install("--yes"))
        (self.sb.target / "CLAUDE.md").write_bytes(b"# Committed local edit\n")
        h.git("-C", str(self.sb.target), *h.FIXTURE_IDENT, "commit", "-q", "-am", "local work")
        head = self.target_git("rev-parse", "HEAD")
        self.sb.push_change({"rules/dev-tooling.md": "# Upstream change\n"})
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Could not fast-forward", result.output)
        self.assertEqual(self.target_git("rev-parse", "HEAD"), head)
        self.assertEqual(h.backups(self.sb.target), [])
        self.assertEqual(self.target_git("for-each-ref", "refs/heads/backup"), "")

    # --- --force ------------------------------------------------------------
    def remote_head(self):
        return h.git("-C", str(self.sb.remote), "rev-parse", "refs/heads/master").strip()

    def backup_branches(self):
        return self.target_git("for-each-ref", "--format=%(refname:short)", "refs/heads/backup").split()

    def test_help_mentions_force(self):
        result = self.install("--help")
        self.assertOk(result)
        self.assertIn(h.translate_flag("--force", self.INTERP), result.output)

    def test_unknown_flag_with_force_exits_1(self):
        result = self.install("--force", "--bogus")
        self.assertEqual(result.returncode, 1, result)
        self.assertFalse(self.sb.target.exists())

    def test_force_on_a_fresh_target_clones(self):
        result = self.install("--yes", "--force")
        self.assertOk(result)
        self.assertIn("Cloning into", result.output)
        self.assertEqual(self.target_git("rev-parse", "HEAD"), self.remote_head())

    def test_force_on_a_clean_checkout_updates_without_backups(self):
        self.assertOk(self.install("--yes"))
        self.sb.push_change({"CLAUDE.md": "# Updated rules\n"})
        result = self.install("--yes", "--force")
        self.assertOk(result)
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Updated rules\n")
        self.assertEqual(self.target_git("rev-parse", "HEAD"), self.remote_head())
        self.assertEqual(h.backups(self.sb.target), [])
        self.assertEqual(self.backup_branches(), [])
        self.assertNotIn("Backed up files", result.output)

    def test_force_backs_up_local_edits_and_resets(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        local_md = (t / "rules" / "local.md").read_bytes()
        (t / "CLAUDE.md").write_bytes(b"# My local edit\n")
        (t / "rules" / "dev-tooling.md").write_bytes(b"# Staged local edit\n")
        h.git("-C", str(t), "add", "rules/dev-tooling.md")
        (t / "rules" / "mine.md").write_bytes(b"# Local-only rule\n")
        (t / "history.jsonl").write_bytes(b'{"junk": 1}\n')
        self.sb.push_change({"settings.json": json.dumps({"model": "haiku"}) + "\n"})
        result = self.install("--yes", "--force")
        self.assertOk(result)
        baks = h.backups(t)
        self.assertEqual(len(baks), 2, baks)
        self.assertTrue(re.fullmatch(r"CLAUDE\.md\.bak\.\d{14}", baks[0]), baks)
        self.assertTrue(re.fullmatch(r"rules/dev-tooling\.md\.bak\.\d{14}", baks[1]), baks)
        self.assertEqual((t / baks[0]).read_bytes(), b"# My local edit\n")
        self.assertEqual((t / baks[1]).read_bytes(), b"# Staged local edit\n")
        self.assertIn("Backed up files that differed from the repo", result.output)
        for bak in baks:
            self.assertIn("    " + bak, result.output)
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertEqual((t / "rules" / "dev-tooling.md").read_bytes(), b"# Fixture tooling rules\n")
        self.assertEqual(json.loads((t / "settings.json").read_text(encoding="utf-8")), {"model": "haiku"})
        self.assertEqual(self.target_git("rev-parse", "HEAD"), self.remote_head())
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "HEAD"), "master")
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "@{u}"), "origin/master")
        self.assertEqual(self.target_git("status", "--porcelain", "--untracked-files=no"), "")
        # Untracked and ignored files are never touched.
        self.assertEqual((t / "rules" / "local.md").read_bytes(), local_md)
        self.assertEqual((t / "rules" / "mine.md").read_bytes(), b"# Local-only rule\n")
        self.assertEqual((t / "history.jsonl").read_bytes(), b'{"junk": 1}\n')
        self.assertEqual(self.backup_branches(), [])

    def test_force_keeps_local_commits_on_a_backup_branch(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        (t / "CLAUDE.md").write_bytes(b"# Committed local edit\n")
        h.git("-C", str(t), *h.FIXTURE_IDENT, "commit", "-q", "-am", "local work")
        local = self.target_git("rev-parse", "HEAD")
        self.sb.push_change({"rules/dev-tooling.md": "# Upstream change\n"})
        result = self.install("--yes", "--force")
        self.assertOk(result)
        branches = self.backup_branches()
        self.assertEqual(len(branches), 1, branches)
        self.assertTrue(re.fullmatch(r"backup/\d{14}", branches[0]), branches)
        self.assertEqual(self.target_git("rev-parse", branches[0]), local)
        self.assertIn(branches[0], result.output)
        self.assertEqual(self.target_git("rev-parse", "refs/heads/master"), self.remote_head())
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertEqual((t / "rules" / "dev-tooling.md").read_bytes(), b"# Upstream change\n")
        self.assertEqual(h.backups(t), [])

    def test_force_keeps_commits_of_a_detached_head(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        h.git("-C", str(t), "checkout", "-q", "--detach")
        (t / "CLAUDE.md").write_bytes(b"# Detached work\n")
        h.git("-C", str(t), *h.FIXTURE_IDENT, "commit", "-q", "-am", "detached work")
        detached = self.target_git("rev-parse", "HEAD")
        result = self.install("--yes", "--force")
        self.assertOk(result)
        branches = self.backup_branches()
        self.assertEqual(len(branches), 1, branches)
        self.assertEqual(self.target_git("rev-parse", branches[0]), detached)
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "HEAD"), "master")
        self.assertEqual(self.target_git("rev-parse", "HEAD"), self.remote_head())

    def test_force_backs_up_an_untracked_file_the_repo_now_tracks(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        (t / "rules" / "new-rule.md").write_bytes(b"# My own version\n")
        (t / "rules" / "same.md").write_bytes(b"# Same\n")
        self.sb.push_change({"rules/new-rule.md": "# Upstream version\n", "rules/same.md": "# Same\n"})
        result = self.install("--yes", "--force")
        self.assertOk(result)
        baks = h.backups(t)
        self.assertEqual(len(baks), 1, baks)
        self.assertTrue(re.fullmatch(r"rules/new-rule\.md\.bak\.\d{14}", baks[0]), baks)
        self.assertEqual((t / baks[0]).read_bytes(), b"# My own version\n")
        self.assertEqual((t / "rules" / "new-rule.md").read_bytes(), b"# Upstream version\n")
        self.assertEqual(self.target_git("rev-parse", "HEAD"), self.remote_head())

    def test_force_with_unreachable_remote_changes_nothing(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        (t / "CLAUDE.md").write_bytes(b"# My local edit\n")
        (t / "rules" / "dev-tooling.md").unlink()
        head = self.target_git("rev-parse", "HEAD")
        self.sb.remote.rename(self.sb.root / "remote-away.git")
        before = h.snapshot(t)
        result = self.install("--yes", "--force")
        self.assertOk(result)
        self.assertIn("Cannot reach", result.output)
        self.assertEqual(self.target_git("rev-parse", "HEAD"), head)
        self.assertEqual(h.backups(t), [])
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# My local edit\n")
        self.assertFalse((t / "rules" / "dev-tooling.md").exists())
        self.assertNotIn("Restored", result.output)
        worktree = lambda snap: {k: v for k, v in snap.items() if not k.startswith(".git/")}
        self.assertEqual(worktree(h.snapshot(t)), worktree(before))

    def test_force_with_a_foreign_origin_still_exits_1(self):
        self.sb.target.mkdir()
        h.git("init", "-q", "-b", "master", cwd=self.sb.target)
        h.git("remote", "add", "origin", "https://example.invalid/someone/other.git", cwd=self.sb.target)
        (self.sb.target / "settings.json").write_bytes(b'{"mine": true}\n')
        before = h.snapshot(self.sb.target)
        result = self.install("--yes", "--force")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("is a git repo with a different origin", result.output)
        self.assertEqual(h.snapshot(self.sb.target), before)

    def test_force_in_place_notes_it_does_not_apply(self):
        self.assertOk(self.install("--yes"))
        t = self.sb.target
        (t / "CLAUDE.md").write_bytes(b"# My local edit\n")
        head = self.target_git("rev-parse", "HEAD")
        result = self.install("--yes", "--force", script_dir=t)
        self.assertOk(result)
        self.assertIn("using it in place", result.output)
        self.assertIn(h.translate_flag("--force", self.INTERP) + " doesn't apply", result.output)
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# My local edit\n")
        self.assertEqual(self.target_git("rev-parse", "HEAD"), head)
        self.assertEqual(h.backups(t), [])

    def test_missing_tracked_files_are_restored(self):
        self.assertOk(self.install("--yes"))
        (self.sb.target / "CLAUDE.md").unlink()
        (self.sb.target / "rules" / "dev-tooling.md").unlink()
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Restored 2 missing tracked file(s).", result.output)
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertTrue((self.sb.target / "rules" / "dev-tooling.md").is_file())

    def test_foreign_origin_exits_1_and_changes_nothing(self):
        self.sb.target.mkdir()
        h.git("init", "-q", "-b", "master", cwd=self.sb.target)
        h.git("remote", "add", "origin", "https://example.invalid/someone/other.git", cwd=self.sb.target)
        (self.sb.target / "settings.json").write_bytes(b'{"mine": true}\n')
        before = h.snapshot(self.sb.target)
        result = self.install("--yes")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("is a git repo with a different origin (https://example.invalid/someone/other.git)",
                      result.output)
        self.assertEqual(h.snapshot(self.sb.target), before)

    def test_repo_without_origin_exits_1(self):
        self.sb.target.mkdir()
        h.git("init", "-q", "-b", "master", cwd=self.sb.target)
        before = h.snapshot(self.sb.target)
        result = self.install("--yes")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("different origin (none)", result.output)
        self.assertEqual(h.snapshot(self.sb.target), before)

    def test_origin_spelled_differently_is_still_recognized(self):
        self.assertOk(self.install("--yes"))
        variant = str(self.sb.remote)[:-len(".git")].upper() + "/"   # no .git, other case, trailing slash
        h.git("-C", str(self.sb.target), "remote", "set-url", "origin", variant)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("is an abc-claude checkout - updating it", result.output)

    def test_unreachable_repo_exits_1_with_sign_in_hint(self):
        missing = self.sb.root / "no-such-repo.git"
        result = self.install("--yes", env=self.sb.env(ABC_CLAUDE_REPO=missing))
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("Cannot reach", result.output)
        self.assertIn("gh auth login", result.output)
        self.assertFalse(self.sb.target.exists())

    def test_run_in_place_from_the_target(self):
        self.assertOk(self.install("--yes"))
        h.git("-C", str(self.sb.target), "checkout", "-q", "-b", "work")
        result = self.install("--yes", script_dir=self.sb.target)
        self.assertOk(result)
        self.assertIn("using it in place", result.output)
        self.assertNotIn("not master: only master is installed", result.output)

    def test_run_from_a_fresh_clone_elsewhere_into_missing_target(self):
        clone = self.sb.root / "clone"
        h.git("clone", "-q", str(self.sb.remote), str(clone))
        env = self.sb.env(ABC_CLAUDE_REPO=self.sb.root / "ignored.git")
        result = self.install("--yes", script_dir=clone, env=env)
        self.assertOk(result)
        self.assertIn("Installing from local checkout", result.output)
        self.assertEqual(self.target_git("config", "--get", "remote.origin.url"), str(self.sb.remote))
        self.assertNotIn("is behind its origin/master", result.output)
        self.assertNotIn("not master: only master is installed", result.output)

    # --- final review: the clone's master is what gets installed -------------
    CLONE_BEHIND = ("[abc-claude] The clone's master is behind its origin/master: installing the older commit. "
                    "Run git pull --ff-only in the clone for the latest.")
    CLONE_NO_MASTER = ("has no usable master branch (install.sh or .gitignore missing). "
                       "In the clone, run: git checkout master, then git pull --ff-only.")

    def make_clone(self):
        clone = self.sb.root / "clone"
        h.git("clone", "-q", str(self.sb.remote), str(clone))
        return clone

    def clone_env(self):
        return self.sb.env(ABC_CLAUDE_REPO=self.sb.root / "ignored.git")

    def test_clone_behind_origin_on_detached_head_warns_and_installs_its_master(self):
        clone = self.make_clone()
        self.sb.push_change({"CLAUDE.md": "# Newer rules\n"})
        h.git("-C", str(clone), "fetch", "-q")
        h.git("-C", str(clone), "checkout", "-q", "--detach")
        result = self.install("--yes", script_dir=clone, env=self.clone_env())
        self.assertOk(result)
        self.assertIn(self.CLONE_BEHIND, result.output)
        self.assertIn("[abc-claude] The clone is on a detached HEAD, not master: only master is installed.",
                      result.output)
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")

    def test_clone_on_another_branch_warns_and_installs_master(self):
        clone = self.make_clone()
        h.git("-C", str(clone), "checkout", "-q", "-b", "work")
        (clone / "CLAUDE.md").write_bytes(b"# Work branch rules\n")
        h.git("-C", str(clone), *h.FIXTURE_IDENT, "commit", "-q", "-am", "work")
        result = self.install("--yes", script_dir=clone, env=self.clone_env())
        self.assertOk(result)
        self.assertIn("[abc-claude] The clone is on work, not master: only master is installed.", result.output)
        self.assertNotIn("is behind its origin/master", result.output)
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")

    def test_clone_whose_master_is_not_abc_claude_exits_1_and_changes_nothing(self):
        clone = self.make_clone()
        c = str(clone)
        h.git("-C", c, "checkout", "-q", "-b", "work")
        h.git("-C", c, "checkout", "-q", "--orphan", "stale")
        h.git("-C", c, "rm", "-rfq", ".")
        (clone / "README.md").write_bytes(b"# Initial commit\n")
        h.git("-C", c, "add", "README.md")
        h.git("-C", c, *h.FIXTURE_IDENT, "commit", "-q", "-m", "Initial commit")
        h.git("-C", c, "branch", "-q", "-f", "master", "stale")
        h.git("-C", c, "checkout", "-q", "work")
        self.sb.target.mkdir()
        (self.sb.target / "settings.json").write_bytes(b'{"mine": true}\n')
        before = h.snapshot(self.sb.target)
        result = self.install("--yes", script_dir=clone, env=self.clone_env())
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("[abc-claude] The clone at ", result.output)
        self.assertIn(self.CLONE_NO_MASTER, result.output)
        self.assertEqual(h.snapshot(self.sb.target), before)

    # --- task 6: adopt ------------------------------------------------------
    def seed_existing_target(self):
        """A non-git ~/.claude with a conflict, a CRLF-only difference, junk and a local-only file."""
        t = self.sb.target
        files = {
            "settings.json": b'{"model": "sonnet"}\r\n',          # conflict: differs in content
            "CLAUDE.md": b"# Fixture global rules\r\n",            # differs only in line endings
            "history.jsonl": b'{"junk": 1}\r\n',                   # Claude Code data, ignored
            "projects/p/memory/MEMORY.md": b"memory\r\n",          # ignored
            "skills/synced/x/SKILL.md": b"synced\n",               # ignored
            "rules/mine.md": b"# Local-only rule\n",               # untracked, reported
        }
        h.Sandbox.write_files(t, files)
        return files

    def test_adopt_backs_up_conflicts_keeps_junk_and_reports_local_only(self):
        files = self.seed_existing_target()
        result = self.install("--yes")
        self.assertOk(result)
        t = self.sb.target
        baks = h.backups(t)
        self.assertEqual(len(baks), 1, baks)
        self.assertTrue(re.fullmatch(r"settings\.json\.bak\.\d{14}", baks[0]), baks)
        self.assertEqual((t / baks[0]).read_bytes(), files["settings.json"])
        for rel in ("history.jsonl", "projects/p/memory/MEMORY.md", "skills/synced/x/SKILL.md", "rules/mine.md"):
            self.assertEqual((t / rel).read_bytes(), files[rel], rel)
        for rel in h.tracked_files(t):
            self.assertNotIn(b"\r\n", (t / rel).read_bytes(), rel)
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertIn("Local-only files to review", result.output)
        self.assertIn("    rules/mine.md", result.output)
        self.assertNotIn("history.jsonl", result.output)
        self.assertIn("    " + baks[0], result.output)
        self.assertIn("Rewrote 1 tracked file(s)", result.output)
        self.assertIn("Adopted ", result.output)
        self.assertEqual(self.target_git("status", "--porcelain"), "?? rules/mine.md")
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "@{u}"), "origin/master")

    def test_rerun_after_adopt_makes_no_new_backups(self):
        self.seed_existing_target()
        self.assertOk(self.install("--yes"))
        first = h.backups(self.sb.target)
        self.assertOk(self.install("--yes"))
        self.assertEqual(h.backups(self.sb.target), first)

    def test_rerun_after_interrupted_adopt_recovers(self):
        files = self.seed_existing_target()
        t = self.sb.target
        h.git("init", "-q", "-b", "master", cwd=t)
        h.git("remote", "add", "origin", str(self.sb.remote), cwd=t)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Found an unfinished adopt in ", result.output)
        self.assertIn(": starting it again.", result.output)
        baks = h.backups(t)
        self.assertEqual(len(baks), 1, baks)
        self.assertTrue(re.fullmatch(r"settings\.json\.bak\.\d{14}", baks[0]), baks)
        self.assertEqual((t / baks[0]).read_bytes(), files["settings.json"])
        for rel in ("history.jsonl", "projects/p/memory/MEMORY.md", "skills/synced/x/SKILL.md", "rules/mine.md"):
            self.assertEqual((t / rel).read_bytes(), files[rel], rel)
        for rel in h.tracked_files(t):
            self.assertNotIn(b"\r\n", (t / rel).read_bytes(), rel)
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "@{u}"), "origin/master")
        # HEAD is born: rev-parse --verify raises via h.git's check=True if not.
        self.assertNotEqual(self.target_git("rev-parse", "--verify", "HEAD"), "")

    def test_rerun_from_clone_after_interrupted_adopt_recovers(self):
        clone = self.make_clone()
        files = self.seed_existing_target()
        t = self.sb.target
        h.git("init", "-q", "-b", "master", cwd=t)
        h.git("remote", "add", "origin", str(clone), cwd=t)   # interrupted before remote set-url
        result = self.install("--yes", script_dir=clone, env=self.clone_env())
        self.assertOk(result)
        self.assertIn("Found an unfinished adopt in ", result.output)
        self.assertIn(": starting it again.", result.output)
        self.assertIn("Adopted ", result.output)
        self.assertEqual(self.target_git("config", "--get", "remote.origin.url"), str(self.sb.remote))
        self.assertEqual(self.target_git("rev-parse", "--abbrev-ref", "@{u}"), "origin/master")
        self.assertEqual((t / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        baks = h.backups(t)
        self.assertEqual(len(baks), 1, baks)
        self.assertEqual((t / baks[0]).read_bytes(), files["settings.json"])

    def test_run_from_clone_elsewhere_adopts_with_clone_origin(self):
        clone = self.sb.root / "clone"
        h.git("clone", "-q", str(self.sb.remote), str(clone))
        (clone / "CLAUDE.md").write_bytes(b"# Uncommitted edit in the clone\n")
        self.sb.target.mkdir()
        (self.sb.target / "history.jsonl").write_bytes(b"junk\n")
        env = self.sb.env(ABC_CLAUDE_REPO=self.sb.root / "ignored.git")
        result = self.install("--yes", script_dir=clone, env=env)
        self.assertOk(result)
        self.assertIn("has uncommitted edits", result.output)
        self.assertEqual(self.target_git("config", "--get", "remote.origin.url"),
                         h.git("-C", str(clone), "config", "--get", "remote.origin.url").strip())
        self.assertEqual((self.sb.target / "CLAUDE.md").read_bytes(), b"# Fixture global rules\n")
        self.assertEqual((self.sb.target / "history.jsonl").read_bytes(), b"junk\n")

    def test_failed_adopt_leaves_no_git_dir(self):
        self.sb.target.mkdir()
        (self.sb.target / "settings.json").write_bytes(b"{}\n")
        empty = self.sb.root / "empty.git"
        h.git("init", "-q", "--bare", str(empty))
        result = self.install("--yes", env=self.sb.env(ABC_CLAUDE_REPO=empty))
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("Nothing was changed.", result.output)
        self.assertFalse((self.sb.target / ".git").exists())
        self.assertEqual((self.sb.target / "settings.json").read_bytes(), b"{}\n")

    def test_adopt_of_a_master_without_gitignore_aborts(self):
        seed = self.sb.root / "bad-seed"
        bad = self.sb.root / "bad.git"
        seed.mkdir()
        h.git("init", "-q", "-b", "master", cwd=seed)
        (seed / "README.md").write_bytes(b"# Not abc-claude\n")
        h.git("add", "README.md", cwd=seed)
        h.git(*h.FIXTURE_IDENT, "commit", "-q", "-m", "Initial commit", cwd=seed)
        h.git("clone", "-q", "--bare", str(seed), str(bad))
        self.sb.target.mkdir()
        (self.sb.target / "settings.json").write_bytes(b"{}\n")
        result = self.install("--yes", env=self.sb.env(ABC_CLAUDE_REPO=bad))
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("[abc-claude] The fetched master has no .gitignore. Nothing was changed.", result.output)
        self.assertFalse((self.sb.target / ".git").exists())
        self.assertEqual((self.sb.target / "settings.json").read_bytes(), b"{}\n")

    def test_unborn_head_next_to_a_local_branch_keeps_the_history(self):
        t = self.sb.target
        t.mkdir()
        h.git("init", "-q", "-b", "master", cwd=t)
        h.git("remote", "add", "origin", str(self.sb.remote), cwd=t)
        (t / "notes.md").write_bytes(b"# My notes\n")
        h.git("add", "notes.md", cwd=t)
        h.git(*h.FIXTURE_IDENT, "commit", "-q", "-m", "local work", cwd=t)
        commit = self.target_git("rev-parse", "refs/heads/master")
        h.git("checkout", "-q", "--orphan", "wip", cwd=t)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertNotIn("Found an unfinished adopt", result.output)
        self.assertTrue((t / ".git").is_dir())
        self.assertEqual(self.target_git("rev-parse", "refs/heads/master"), commit)

    # --- task 7: machine-local ----------------------------------------------
    def test_local_md_created_from_template_under_yes(self):
        self.assertOk(self.install("--yes"))
        text = (self.sb.target / "rules" / "local.md").read_bytes().decode("utf-8")
        self.assertNotIn("\r", text)
        self.assertNotIn("{{", text)
        self.assertRegex(text, r"(?m)^This machine: \S.*\.$")
        self.assertNotIn("No admin rights", text)
        self.assertEqual(self.target_git("status", "--porcelain"), "")

    def test_local_md_prompts_use_answers(self):
        result = self.install(stdin="Spare laptop\nn\n")
        self.assertOk(result)
        text = (self.sb.target / "rules" / "local.md").read_text(encoding="utf-8")
        self.assertIn("This machine: Spare laptop.\n", text)
        self.assertIn("No admin rights or Developer Mode here: don't suggest elevated installs, symlinks "
                      "or HKLM edits.\n", text)

    def test_existing_local_md_is_unchanged(self):
        self.sb.target.mkdir()
        h.Sandbox.write_files(self.sb.target, {"rules/local.md": b"# Mine\r\nkeep me\r\n"})
        result = self.install("--yes")
        self.assertOk(result)
        self.assertEqual((self.sb.target / "rules" / "local.md").read_bytes(), b"# Mine\r\nkeep me\r\n")
        self.assertIn("rules/local.md exists - leaving it unchanged.", result.output)

    def test_git_identity_from_global_config(self):
        result = self.install("--yes")
        self.assertOk(result)
        self.assertEqual(self.target_git("config", "--local", "user.name"), "Test User")
        self.assertEqual(self.target_git("config", "--local", "user.email"), "test@example.com")
        self.assertIn("Git identity for this repo: Test User <test@example.com>.", result.output)

    def test_git_identity_left_unset_with_warning(self):
        self.sb.set_global_identity(None, None)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Git identity for this repo is not set", result.output)
        local = h.git("-C", str(self.sb.target), "config", "--local", "--get", "user.name", check=False)
        self.assertEqual(local.strip(), "")

    # --- task 8: checks -----------------------------------------------------
    def test_no_managed_settings(self):
        result = self.install("--yes")
        self.assertIn("No managed settings found.", result.output)
        self.assertIn("python resolves: Python ", result.output)

    def test_a_python_that_does_not_run_is_passed_over_for_one_that_does(self):
        store_aliases(self.sb)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("python resolves: Python ", result.output)

    def test_managed_settings_reported_with_affected_keys(self):
        managed = self.sb.root / "managed-settings.json"
        managed.write_text(json.dumps({"companyAnnouncements": ["hi"], "statusLine": {"type": "command"},
                                       "allowManagedHooksOnly": True}), encoding="utf-8")
        paths = str(self.sb.no_managed) + ";" + str(managed)
        result = self.install("--yes", env=self.sb.env(ABC_CLAUDE_MANAGED_PATHS=paths))
        self.assertOk(result)
        self.assertIn("Managed settings found: " + str(managed), result.output)
        self.assertIn("Managed keys that affect this config: allowManagedHooksOnly, statusLine\n", result.output)
        self.assertNotIn("companyAnnouncements", result.output)

    def test_unparseable_managed_settings_is_a_warning(self):
        managed = self.sb.root / "managed-settings.json"
        managed.write_text("{not json", encoding="utf-8")
        result = self.install("--yes", env=self.sb.env(ABC_CLAUDE_MANAGED_PATHS=managed))
        self.assertOk(result)
        self.assertIn("Could not parse " + str(managed) + " as JSON.", result.output)

    # --- task 9: plugin sync ------------------------------------------------
    def test_plugin_sync_installs_only_missing(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official"])
        result = self.install("--yes")
        self.assertOk(result)
        calls = self.sb.claude_calls()
        self.assertIn("plugin list --json", calls)
        self.assertIn("plugin marketplace list --json", calls)
        self.assertIn("plugin marketplace add example/extra-market", calls)
        self.assertIn("plugin install beta@extra-market", calls)
        self.assertNotIn("plugin install alpha@claude-plugins-official", calls)
        self.assertIn("Installed: marketplace extra-market, beta@extra-market", result.output)
        self.assertIn("Already present: alpha@claude-plugins-official", result.output)
        # The fake CLI rewrote settings.json on install; the installer restores the tracked copy.
        self.assertIn("Restored settings.json", result.output)
        self.assertEqual(self.target_git("status", "--porcelain"), "")

    def test_plugin_sync_second_run_installs_nothing(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official"])
        self.assertOk(self.install("--yes"))
        first = len(self.sb.claude_calls())
        result = self.install("--yes")
        self.assertOk(result)
        second = self.sb.claude_calls()[first:]
        self.assertEqual([c for c in second if not c.endswith("--json")], [], second)
        self.assertIn("Already present: marketplace extra-market, alpha@claude-plugins-official, beta@extra-market",
                      result.output)

    def test_plugin_install_failure_is_a_warning(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official"], fail=["beta@extra-market"])
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Could not install beta@extra-market.", result.output)
        self.assertIn("Failed: beta@extra-market", result.output)

    def test_marketplace_add_failure_is_a_warning(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official"], fail=["example/extra-market"])
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("Could not add marketplace extra-market (example/extra-market).", result.output)
        self.assertIn("Failed: marketplace extra-market", result.output)

    def test_unsupported_marketplace_source_type_is_a_warning(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official"])
        self.assertOk(self.install("--yes"))
        settings_path = self.sb.target / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["extraKnownMarketplaces"]["odd-market"] = {"source": {"source": "npm", "package": "example-market"}}
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn(
            "Marketplace odd-market has a source type the installer can't add: add it with claude plugin marketplace add.",
            result.output)
        self.assertIn("marketplace odd-market", result.output)
        self.assertIn("Failed:", result.output)

    def test_prune_only_reports_under_yes(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official", "beta@extra-market",
                                     "gamma@claude-plugins-official"], marketplaces=["claude-plugins-official", "extra-market"])
        result = self.install("--yes", "--prune")
        self.assertOk(result)
        self.assertIn("Installed but not in settings.json: gamma@claude-plugins-official", result.output)
        self.assertIn("Non-interactive run: prune only reports.", result.output)
        self.assertFalse(any(c.startswith("plugin uninstall") for c in self.sb.claude_calls()))

    def test_prune_interactive_uninstalls_after_yes(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official", "beta@extra-market",
                                     "gamma@claude-plugins-official"], marketplaces=["claude-plugins-official", "extra-market"])
        self.assertOk(self.install("--yes"))
        result = self.install("--prune", stdin="y\n")
        self.assertOk(result)
        self.assertIn("plugin uninstall gamma@claude-plugins-official", self.sb.claude_calls())
        self.assertIn("Uninstalled gamma@claude-plugins-official.", result.output)
        self.assertNotIn("gamma@claude-plugins-official", self.sb.claude_plugins())

    def test_claude_missing_skips_plugin_sync(self):
        result = self.install("--yes")
        self.assertOk(result)
        self.assertIn("claude is not on PATH - skipping plugin sync.", result.output)

    def test_builtin_plugins_are_not_reported_or_pruned(self):
        self.sb.fake_claude(plugins=["alpha@claude-plugins-official", "beta@extra-market", "cc-plugin-verbs@builtin"],
                            marketplaces=["claude-plugins-official", "extra-market"])
        result = self.install("--prune", stdin="\n\n\ny\n")
        self.assertOk(result)
        self.assertNotIn("@builtin", result.output)
        self.assertFalse(any(c.startswith("plugin uninstall") for c in self.sb.claude_calls()))

    # --- plugin tools -------------------------------------------------------
    MEDIA_TOOLS = ("ffmpeg", "ffprobe", "yt-dlp", "deno")

    def enable(self, **plugins):
        """Push a settings.json whose enabledPlugins is `plugins` ('__' in a name stands for '@', '_' for '-')."""
        ids = {name.replace("__", "@").replace("_", "-"): on for name, on in plugins.items()}
        self.sb.push_change({"settings.json": json.dumps({"enabledPlugins": ids}) + "\n"})

    def test_missing_tools_of_enabled_plugins_are_warnings(self):
        self.enable(pyright_lsp__claude_plugins_official=True, csharp_lsp__claude_plugins_official=False)
        result = self.install("--yes", env=self.sb.env_without("pyright-langserver", "csharp-ls"))
        self.assertOk(result)
        self.assertIn("'pyright-langserver' is not on PATH: the pyright-lsp plugin needs it. "
                      "Install it with: npm install -g pyright", result.output)
        self.assertNotIn("csharp-ls", result.output)

    def test_present_tools_are_left_alone(self):
        self.enable(pyright_lsp__claude_plugins_official=True, watch__claude_video=True)
        for tool in self.MEDIA_TOOLS + ("pyright-langserver", "winget", "apt-get", "brew", "pipx"):
            self.sb.fake_tool(tool)
        result = self.install("--yes")
        self.assertOk(result)
        self.assertNotIn("pyright-langserver", result.output)
        self.assertEqual(self.sb.tool_calls(), [])

    def test_media_tools_are_not_installed_when_watch_is_off(self):
        self.enable(watch__claude_video=False)
        for tool in ("winget", "apt-get", "brew", "pipx"):
            self.sb.fake_tool(tool)
        self.assertOk(self.install("--yes", env=self.sb.env_without(*self.MEDIA_TOOLS)))
        self.assertEqual(self.sb.tool_calls(), [])

    @unittest.skipUnless(h.IS_WINDOWS, "winget is Windows only")
    def test_media_tools_install_with_winget(self):
        # One missing program per run: install.ps1 re-reads the machine's PATH
        # after an install, so it could find the others really installed.
        self.enable(watch__claude_video=True)
        self.sb.fake_tool("winget")
        cases = (("ffmpeg", "ffmpeg", "Gyan.FFmpeg"), ("ffprobe", "ffmpeg", "Gyan.FFmpeg"),
                 ("yt-dlp", "yt-dlp", "yt-dlp.yt-dlp"), ("deno", "deno", "DenoLand.Deno"))
        for missing, name, winget_id in cases:
            with self.subTest(missing=missing):
                for tool in self.MEDIA_TOOLS:
                    self.sb.fake_tool(tool)
                for stub in (missing, missing + ".cmd"):
                    (self.sb.bin / stub).unlink()
                before = len(self.sb.tool_calls())
                result = self.install("--yes", env=self.sb.env_without(missing))
                self.assertOk(result)
                self.assertIn("Installed '%s'." % name, result.output)
                calls = self.sb.tool_calls()[before:]
                self.assertEqual(len(calls), 1, calls)
                self.assertIn("winget install --id %s -e --scope user" % winget_id, calls[0])

    @unittest.skipUnless(h.IS_WINDOWS, "winget is Windows only")
    def test_a_media_tool_that_installs_is_not_a_warning(self):
        self.enable(watch__claude_video=True)
        self.sb.fake_tool("winget")
        self.sb.fake_claude(plugins=["watch@claude-video"])
        result = self.install("--yes", env=self.sb.env_without("yt-dlp"))
        self.assertOk(result)
        self.assertIn("Installed 'yt-dlp'.", result.output)
        self.assertNotIn("warning(s)", result.output)

    @unittest.skipIf(h.IS_WINDOWS, "apt-get and pipx are for Linux")
    def test_media_tools_install_with_apt_and_pipx(self):
        self.enable(watch__claude_video=True)
        for tool in ("sudo", "apt-get", "pipx"):
            self.sb.fake_tool(tool)
        result = self.install("--yes", env=self.sb.env_without("brew", "pacman", *self.MEDIA_TOOLS))
        self.assertOk(result)
        calls = self.sb.tool_calls()
        self.assertIn("apt-get install -y ffmpeg", calls)
        self.assertIn("pipx install yt-dlp[default,curl-cffi]", calls)

    def test_media_tool_install_failure_is_a_warning(self):
        self.enable(watch__claude_video=True)
        for tool in ("winget", "choco", "scoop", "sudo", "apt-get", "pipx"):
            self.sb.fake_tool(tool, code=1)
        result = self.install("--yes", env=self.sb.env_without("brew", "pacman", *self.MEDIA_TOOLS))
        self.assertOk(result)
        # install.ps1 re-reads the machine's PATH after each try, so it can find a really installed ffmpeg.
        if self.INTERP == "sh":
            self.assertIn("Could not install 'ffmpeg'", result.output)


class ShTests(InstallerScenarios, unittest.TestCase):
    INTERP = "sh"


class WindowsPowerShellTests(InstallerScenarios, unittest.TestCase):
    INTERP = "powershell"


class PwshTests(InstallerScenarios, unittest.TestCase):
    INTERP = "pwsh"


# --- offers: dependencies and plugin programs -----------------------------------
# Each missing program is offered with `Install <name>? (y/n) [y]`. The scenarios start from a checkout an
# earlier run left (rules/local.md, git identity), so the offers are the only prompts, and from a sandbox
# where every offered program is already installed except the ones a test hides.
PROMPT = re.compile(r"Install ([^?\n]+)\? \(y/n\) \[y\]")
OFFER_PLUGINS = {
    "alpha@claude-plugins-official": True,
    "beta@extra-market": False,
    "chrome-devtools-mcp@claude-plugins-official": True,
    "pyright-lsp@claude-plugins-official": True,
    "csharp-lsp@claude-plugins-official": True,
    "watch@claude-video": True,
}
OFFER_SETTINGS = {
    "model": "opus",
    "enabledPlugins": OFFER_PLUGINS,
    "extraKnownMarketplaces": {
        "extra-market": {"source": {"source": "github", "repo": "example/extra-market"}},
        "claude-video": {"source": {"source": "github", "repo": "bradautomates/claude-video"}},
    },
}
INSTALLED_PLUGINS = [pid for pid in OFFER_PLUGINS if pid != "beta@extra-market"]
MARKETPLACES = ["claude-plugins-official", "extra-market", "claude-video"]
# What a prompt for each program must mention, and the programs a missing one takes with it.
OFFER_NAMES = {"claude": r"claude", "gh": r"\bgh\b|github", "node": r"node", "pyright": r"pyright",
               "dotnet": r"\.net|dotnet", "csharp": r"csharp", "deno": r"deno", "unzip": r"unzip"}
HIDE = {"claude": ("claude",), "gh": ("gh",), "node": ("node", "npm", "npx"), "pyright": ("pyright", "pyright-langserver"),
        "dotnet": ("dotnet", "csharp-ls"), "csharp": ("csharp-ls",), "deno": ("deno",), "unzip": ("unzip",)}
EVERY_OFFER = ("claude", "gh", "node", "pyright", "dotnet", "deno")
FAILURE_WORDS = ("could not", "couldn't", "failed", "unable", "cannot", "can't")


def offer_files():
    return {"settings.json": json.dumps(OFFER_SETTINGS, indent=2) + "\n"}


def prompts(result):
    return [name.strip() for name in PROMPT.findall(result.output)]


def calls_of(calls, name):
    return [c for c in calls if c.split()[0] == name]


def has_tokens(call, *tokens):
    return all(token in call.split() for token in tokens)


def lines_without_prompts(result):
    """The output lines, with each prompt cut out: a prompt has no newline, so a piped run's next message
    follows it on the same line."""
    return [re.sub(r"(\[abc-claude\] )?Install [^?\n]+\? \(y/n\) \[y\]:? ?", "", line)
            for line in result.output.splitlines()]


def warned_about(result, word):
    """A message that mentions `word` and a failure."""
    return any(word.lower() in line.lower() and any(f in line.lower() for f in FAILURE_WORDS)
               for line in lines_without_prompts(result))


def same_dir(a, b):
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


def npm_prefix(call):
    tokens = call.split()
    for i, token in enumerate(tokens):
        if token == "--prefix":
            return tokens[i + 1]
        if token.startswith("--prefix="):
            return token.split("=", 1)[1]
    return None


class OfferHelpers:
    INTERP = None
    FLAVOUR = None   # "windows" (winget) or "linux" (apt, dnf)

    def install(self, *args, **kwargs):
        return self.sb.run(self.INTERP, *args, **kwargs)

    def assertOk(self, result):
        self.assertEqual(result.returncode, 0, result)

    def hidden(self, missing):
        return [name for key in missing for name in HIDE[key]]

    def offer(self, missing, stdin="", args=(), env=None, **kwargs):
        """An interactive run with the programs of `missing` uninstalled."""
        self.sb.fake_claude(plugins=INSTALLED_PLUGINS, marketplaces=MARKETPLACES, installed="claude" not in missing)
        if env is None:
            env = self.sb.env_without(*self.hidden(missing))
        return self.install(*args, stdin=stdin, env=env, **kwargs)

    def rerun(self, missing, stdin="", extra_dirs=()):
        """Another run in a new terminal: the registry PATH, and `extra_dirs` (as ~/.bashrc adds them)."""
        env = self.sb.new_terminal(self.sb.env_without(*self.hidden(missing)), extra_dirs)
        return self.install(stdin=stdin, env=env)

    def installer_ps_calls(self):
        """The child PowerShells install.sh started, without its registry PATH reads."""
        return [c for c in self.sb.ps_calls() if "GetEnvironmentVariable" not in c]

    def activity(self):
        return len(self.sb.tool_calls()), len(self.sb.web_requests()), len(self.installer_ps_calls())

    def assertSecondRunQuiet(self, missing, extra_dirs=()):
        before = self.activity()
        result = self.rerun(missing, "n\n" * 12, extra_dirs)
        self.assertOk(result)
        self.assertEqual(prompts(result), [], result)
        self.assertEqual(self.activity(), before, result)

    def assertPrompted(self, result, key):
        names = prompts(result)
        self.assertEqual(len(names), 1, result)
        self.assertRegex(names[0], "(?i)" + OFFER_NAMES[key])

    def assertPromptedFor(self, result, *keys, allow=()):
        """Every key has a prompt that mentions it; no prompt is for anything but the keys and `allow`."""
        names = prompts(result)
        for key in keys:
            self.assertTrue(any(re.search("(?i)" + OFFER_NAMES[key], n) for n in names), (key, names, result))
        for name in names:
            self.assertTrue(any(re.search("(?i)" + OFFER_NAMES[key], name) for key in keys + tuple(allow)),
                            (name, result))

    def with_manager(self):
        """Make a package manager available, for the tests that install gh."""

    def assertClaudeInstallerUsed(self):
        requests = self.sb.web_requests()
        if self.FLAVOUR == "linux":
            self.assertIn("https://claude.ai/install.sh", requests)
            self.assertNotIn("https://claude.ai/install.ps1", requests)
            return
        self.assertIn("https://claude.ai/install.ps1", requests)
        self.assertNotIn("https://claude.ai/install.sh", requests)
        if self.INTERP == "sh":
            # claude.ai/install.sh exits 1 on Git Bash: install.sh runs the PowerShell installer in a child.
            children = self.installer_ps_calls()
            self.assertEqual(len(children), 1, children)
            self.assertIn("https://claude.ai/install.ps1", children[0])
            self.assertIn("iex", children[0])

    def local_bin(self):
        return self.sb.home / ".local" / "bin"

    def occurrences(self, path_value, directory):
        return sum(1 for entry in path_value.split(os.pathsep) if entry and same_dir(entry, directory))

    # --- Claude Code (before the plugin sync) ---------------------------------
    def test_claude_yes_installs_it_and_syncs_plugins_in_the_same_run(self):
        self.sb.serve_claude()
        result = self.offer(["claude"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        self.assertClaudeInstallerUsed()
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertIn("Installed: beta@extra-market", result.output)
        self.assertNotIn("claude is not on PATH", result.output)

    def test_claude_no_installs_nothing_and_skips_the_plugin_sync(self):
        self.sb.serve_claude()
        result = self.offer(["claude"], "n\n")
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        self.assertEqual(self.sb.web_requests(), [])
        self.assertEqual(self.installer_ps_calls(), [])
        self.assertEqual(self.sb.claude_calls(), [])
        self.assertIn("claude is not on PATH - skipping plugin sync.", result.output)

    def test_claude_failed_install_warns_and_the_run_continues(self):
        result = self.offer(["claude"], "y\n")   # nothing is served: the download fails
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        self.assertIn("https://claude.ai/install." + ("sh" if self.FLAVOUR == "linux" else "ps1"),
                      self.sb.web_requests())
        self.assertTrue(warned_about(result, "claude"), result)
        self.assertNotRegex(result.output, r"Installed[^\n]*[Cc]laude")
        self.assertIn("claude is not on PATH - skipping plugin sync.", result.output)
        self.assertIn("Done with", result.output)

    def test_claude_install_puts_local_bin_on_path_once(self):
        self.sb.serve_claude()
        result = self.offer(["claude"], "y\n")
        self.assertOk(result)
        paths = self.sb.claude_paths()
        self.assertTrue(paths, result)
        for path in paths:
            self.assertEqual(self.occurrences(path, self.local_bin()), 1, path)

    def test_claude_install_does_not_add_local_bin_when_it_is_on_path(self):
        self.sb.serve_claude()
        self.local_bin().mkdir(parents=True)
        env = self.sb.env_without("claude")
        env["PATH"] = str(self.local_bin()) + os.pathsep + env["PATH"]
        result = self.offer(["claude"], "y\n", env=env)
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        paths = self.sb.claude_paths()
        self.assertTrue(paths, result)
        for path in paths:
            self.assertEqual(self.occurrences(path, self.local_bin()), 1, path)

    def test_claude_installed_in_local_bin_is_found_by_the_next_run(self):
        self.sb.serve_claude()
        result = self.offer(["claude"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        self.assertTrue(any(p.name.startswith("claude") for p in self.local_bin().iterdir()))
        self.assertSecondRunQuiet(["claude"])

    def test_installers_do_not_read_the_answers_typed_for_prompts(self):
        self.with_manager()
        self.sb.serve_claude()
        self.offer(["claude", "gh"], "y\ny\nleft-over answer\nanother one\n")
        reads = [(name, n) for name, n in self.sb.stdin_reads() if name.startswith("script:") or name == "powershell"
                 or name in ("winget", "apt-get")]
        self.assertTrue(reads, self.sb.stdin_reads())
        self.assertEqual([r for r in reads if r[1] != 0], [])

    def test_plugin_installs_do_not_read_the_answers_typed_for_prompts(self):
        result = self.offer(["deno"], "n\n")
        self.assertOk(result)
        self.assertPrompted(result, "deno")
        reads = [r for r in self.sb.stdin_reads() if r[0] == "claude"]
        self.assertTrue(reads, self.sb.stdin_reads())
        self.assertEqual([r for r in reads if r[1] != 0], [])
        self.assertEqual(self.sb.tool_calls(), [])

    def test_end_of_input_takes_the_default_yes(self):
        self.with_manager()
        self.sb.serve_claude()
        result = self.offer(["claude", "gh"], "", timeout=120)
        self.assertOk(result)
        self.assertGreaterEqual(len(prompts(result)), 2, result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertTrue(self.installed_gh_calls(), self.sb.tool_calls())

    def test_enter_takes_the_default_yes(self):
        self.with_manager()
        self.sb.serve_claude()
        result = self.offer(["claude", "gh"], "\n\n\n\n", timeout=120)
        self.assertOk(result)
        self.assertGreaterEqual(len(prompts(result)), 2, result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertTrue(self.installed_gh_calls(), self.sb.tool_calls())

    def path_notes(self, result):
        """Summary lines naming ~/.local/bin as a directory a new terminal may lack."""
        return [line for line in lines_without_prompts(result)
                if re.search(r"\.local[/\\]bin", line) and "new terminal" in line.lower()]

    def test_local_bin_missing_from_the_starting_path_is_named_once(self):
        self.sb.serve_claude()
        self.sb.fake_tool("npm")
        result = self.offer(["claude", "pyright"], "y\ny\n")   # pyright lands in ~/.local/bin too on Linux
        self.assertOk(result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertEqual(len(self.path_notes(result)), 1, result)

    def test_local_bin_on_the_starting_path_is_not_named(self):
        self.sb.serve_claude()
        self.local_bin().mkdir(parents=True)
        env = self.sb.env_without("claude")
        env["PATH"] = str(self.local_bin()) + os.pathsep + env["PATH"]
        result = self.offer(["claude"], "y\n", env=env)
        self.assertOk(result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertEqual(self.path_notes(result), [], result)

    def test_a_failed_offer_is_one_warning_naming_the_command(self):
        self.failing_manager()
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertIn("Done with 1 warning(s).", result.output)
        self.assertTrue(any("could not install 'gh'" in line.lower() and self.GH_COMMAND in line
                            for line in lines_without_prompts(result)), result)

    def push_enabled(self, enabled):
        settings = dict(OFFER_SETTINGS, enabledPlugins=enabled)
        self.sb.push_change({"settings.json": json.dumps(settings, indent=2) + "\n"})

    def test_plugin_programs_are_not_offered_for_disabled_plugins(self):
        self.push_enabled({pid: False for pid in OFFER_PLUGINS})
        result = self.offer(list(EVERY_OFFER), "n\n" * 12)
        self.assertOk(result)
        self.assertPromptedFor(result, "claude", "gh")
        self.assertEqual(len(prompts(result)), 2, result)

    def test_node_is_offered_once_for_pyright_lsp_alone(self):
        self.push_enabled({"pyright-lsp@claude-plugins-official": True})
        result = self.offer(["node", "pyright"], "n\n" * 4)
        self.assertOk(result)
        self.assertPrompted(result, "node")   # pyright isn't asked: there is no npm to install it with
        self.assertIn("'npx' is not on PATH: the pyright-lsp plugin needs it.", result.output)


class WindowsOffers(OfferHelpers):
    """winget is the package manager; Git Bash, Windows PowerShell and pwsh all offer the same programs."""
    FLAVOUR = "windows"

    def setUp(self):
        if not h.IS_WINDOWS:
            self.skipTest("winget is Windows only")
        if h.interpreter_command(self.INTERP) is None:
            self.skipTest(self.INTERP + " is not available here")
        self.sb = h.Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.sb.make_remote(files=offer_files())
        self.sb.seed_checkout()
        self.sb.fake_tool("winget")

    def winget_call(self, package):
        calls = [c for c in self.sb.tool_calls() if c.startswith("winget install") and package in c.split()]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertIn("--id", calls[0].split())
        return calls[0]

    def installed_gh_calls(self):
        return [c for c in self.sb.tool_calls() if c.startswith("winget install") and "GitHub.cli" in c.split()]

    def test_gh_yes_installs_it_with_winget_without_user_scope(self):
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "gh")
        self.assertNotIn("--scope", self.winget_call("GitHub.cli"))
        self.assertSecondRunQuiet(["gh"])

    def test_node_yes_installs_it_with_winget_without_user_scope(self):
        result = self.offer(["node"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "node")
        self.assertNotIn("--scope", self.winget_call("OpenJS.NodeJS.LTS"))
        self.assertNotIn("'npx' is not on PATH", result.output)
        self.assertSecondRunQuiet(["node"])

    def test_pyright_yes_installs_it_with_npm_globally(self):
        self.sb.fake_tool("npm")
        result = self.offer(["pyright"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "pyright")
        calls = [c for c in calls_of(self.sb.tool_calls(), "npm") if "install" in c.split()]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertTrue(has_tokens(calls[0], "pyright") and (has_tokens(calls[0], "-g") or has_tokens(calls[0], "--global")),
                        calls[0])
        self.assertIsNone(npm_prefix(calls[0]))
        self.assertNotIn("'pyright-langserver' is not on PATH", result.output)
        self.assertSecondRunQuiet(["pyright"])

    def test_dotnet_yes_installs_the_sdk_then_csharp_ls_at_0_28_0(self):
        result = self.offer(["dotnet"], "y\ny\n")
        self.assertOk(result)
        self.assertPromptedFor(result, "dotnet", allow=("csharp",))
        winget = self.winget_call("Microsoft.DotNet.SDK.10")
        self.assertNotIn("--scope", winget)
        tool = [c for c in calls_of(self.sb.tool_calls(), "dotnet") if has_tokens(c, "tool", "install")]
        self.assertEqual(len(tool), 1, self.sb.tool_calls())
        self.assertTrue(has_tokens(tool[0], "csharp-ls", "0.28.0") and (has_tokens(tool[0], "-g") or has_tokens(tool[0], "--global")),
                        tool[0])
        calls = self.sb.tool_calls()
        self.assertLess(calls.index(winget), calls.index(tool[0]))
        self.assertNotIn("'csharp-ls' is not on PATH", result.output)
        self.assertSecondRunQuiet(["dotnet"])

    def test_csharp_ls_yes_with_the_sdk_installed_runs_only_the_dotnet_tool(self):
        self.sb.fake_tool("dotnet")
        result = self.offer(["csharp"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "csharp")
        tool = [c for c in calls_of(self.sb.tool_calls(), "dotnet") if has_tokens(c, "tool", "install")]
        self.assertEqual(len(tool), 1, self.sb.tool_calls())
        self.assertTrue(has_tokens(tool[0], "csharp-ls", "0.28.0"), tool[0])
        self.assertEqual(calls_of(self.sb.tool_calls(), "winget"), [])
        self.assertSecondRunQuiet(["csharp"])

    def test_deno_yes_installs_it_with_winget(self):
        result = self.offer(["deno"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "deno")
        self.winget_call("DenoLand.Deno")
        self.assertSecondRunQuiet(["deno"])

    def test_no_to_every_offer_installs_nothing(self):
        self.sb.serve_claude()
        result = self.offer(list(EVERY_OFFER), "n\n" * 12)
        self.assertOk(result)
        # pyright and csharp-ls need the program declined before them, so they may go unasked.
        self.assertPromptedFor(result, "claude", "gh", "node", "dotnet", "deno", allow=("pyright", "csharp"))
        self.assertEqual(self.sb.tool_calls(), [])
        self.assertEqual(self.sb.web_requests(), [])
        self.assertEqual(self.installer_ps_calls(), [])
        self.assertIn("Done", result.output)

    def test_yes_to_every_offer_installs_each_program_before_the_next_one_uses_it(self):
        self.sb.serve_claude()
        result = self.offer(list(EVERY_OFFER), "y\n" * 12)
        self.assertOk(result)
        for package in ("GitHub.cli", "OpenJS.NodeJS.LTS", "Microsoft.DotNet.SDK.10", "DenoLand.Deno"):
            self.winget_call(package)
        calls = self.sb.tool_calls()
        npm = [c for c in calls_of(calls, "npm") if has_tokens(c, "install", "pyright")]
        tool = [c for c in calls_of(calls, "dotnet") if has_tokens(c, "tool", "install", "csharp-ls")]
        self.assertEqual((len(npm), len(tool)), (1, 1), calls)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        for program in ("pyright-langserver", "csharp-ls", "npx"):
            self.assertNotIn("'%s' is not on PATH" % program, result.output)
        self.assertSecondRunQuiet(list(EVERY_OFFER))

    def test_python_from_winget_is_found_behind_the_store_alias(self):
        store_aliases(self.sb)
        result = self.offer([], "y\n", env=self.sb.env_without("python", "python3"))
        self.assertOk(result)
        self.assertIn("--scope user", self.winget_call("Python.Python.3.13"))
        self.assertIn("python resolves: Python ", result.output)

    def test_a_program_only_on_the_registry_path_is_not_offered(self):
        registry_only = self.sb.root / "registry-only"
        h.ft.write_stub_pair(registry_only, "gh")
        self.sb.user_path.write_text(str(registry_only), encoding="utf-8")
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertEqual(prompts(result), [], result)
        self.assertEqual(self.sb.tool_calls(), [])

    def test_package_installs_do_not_read_the_answers_typed_for_prompts(self):
        result = self.offer(["gh"], "y\nleft-over answer\nanother one\n")
        self.assertOk(result)
        self.assertPrompted(result, "gh")
        reads = [r for r in self.sb.stdin_reads() if r[0] == "winget"]
        self.assertTrue(reads, self.sb.stdin_reads())
        self.assertEqual([r for r in reads if r[1] != 0], [])

    def test_a_failed_install_warns_and_the_run_continues_with_the_next_offer(self):
        self.sb.fake_tool("winget", code=1)
        result = self.offer(["gh", "node"], "y\ny\n")
        self.assertOk(result)
        self.winget_call("GitHub.cli")
        self.winget_call("OpenJS.NodeJS.LTS")
        self.assertTrue(warned_about(result, "gh"), result)
        self.assertTrue(warned_about(result, "node"), result)
        self.assertIn("Done with", result.output)

    GH_COMMAND = "winget install --id GitHub.cli -e"

    def failing_manager(self):
        self.sb.fake_tool("winget", code=1)

    def test_the_claude_installer_temp_file_is_removed(self):
        temp = self.sb.root / "temp"
        temp.mkdir()
        url = "https://claude.ai/install.ps1"
        for label, serve in (("download fails", None), ("script exits 1", lambda: self.sb.serve(url, "exit 1\n", action="exit")),
                             ("installs", self.sb.serve_claude)):
            with self.subTest(label):
                if serve:
                    serve()
                before = len(self.sb.web_requests())
                env = self.sb.env_without("claude")
                env.update(TEMP=str(temp), TMP=str(temp))
                result = self.offer(["claude"], "y\n", env=env)
                self.assertOk(result)
                self.assertIn(url, self.sb.web_requests()[before:])
                self.assertEqual(sorted(p.name for p in temp.glob("claude-install-*")), [])
        self.assertTrue(any(p.name.startswith("claude") for p in self.local_bin().iterdir()))

    def test_a_claude_installer_that_calls_exit_warns_and_the_run_continues(self):
        # Anthropic's install.ps1 ends with exit: run in-process, it would end the whole run.
        self.sb.serve("https://claude.ai/install.ps1", "exit 1\n", action="exit")
        result = self.offer(["claude"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "claude")
        self.assertTrue(warned_about(result, "claude"), result)
        self.assertIn("claude is not on PATH - skipping plugin sync.", result.output)
        self.assertIn("Done with", result.output)


class ShWindowsOffers(WindowsOffers, unittest.TestCase):
    INTERP = "sh"


class WindowsPowerShellOffers(WindowsOffers, unittest.TestCase):
    INTERP = "powershell"


class PwshOffers(WindowsOffers, unittest.TestCase):
    INTERP = "pwsh"


class LinuxOffers(OfferHelpers, unittest.TestCase):
    """apt and dnf systems, on Linux or on Git Bash with a fake uname."""
    INTERP = "sh"
    FLAVOUR = "linux"

    def setUp(self):
        if h.interpreter_command("sh") is None:
            self.skipTest("no sh interpreter")
        self.start(h.Sandbox())

    def start(self, sandbox, uid=1000):
        self.sb = sandbox
        self.addCleanup(self.sb.cleanup)
        self.sb.linux(uid=uid)
        self.sb.make_remote(files=offer_files())
        self.sb.seed_checkout()

    GH_COMMAND = "sudo apt-get update && sudo apt-get install -y gh"

    def with_manager(self):
        self.use_apt()

    def failing_manager(self):
        self.sb.fake_tool("apt-get", code=1)
        self.sb.fake_tool("sudo")

    def test_without_sudo_the_printed_command_is_the_one_root_would_run(self):
        self.sb.fake_tool("apt-get")
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertIn("apt-get update && apt-get install -y gh", result.output)
        self.assertEqual(self.installs("apt-get"), [])

    def use_apt(self):
        self.sb.fake_tool("apt-get")
        self.sb.fake_tool("sudo")

    def use_dnf(self):
        self.sb.fake_tool("dnf")
        self.sb.fake_tool("sudo")

    def installs(self, manager):
        return [c for c in calls_of(self.sb.tool_calls(), manager) if "install" in c.split()]

    def installed_gh_calls(self):
        return [c for c in self.sb.tool_calls() if c.split()[0] in ("apt-get", "dnf") and has_tokens(c, "install", "gh")]

    def test_gh_yes_on_apt(self):
        self.use_apt()
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "gh")
        calls = [c for c in self.installs("apt-get") if has_tokens(c, "gh")]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertIn("-y", calls[0].split())
        self.assertIn("sudo apt-get " + calls[0].split(" ", 1)[1], self.sb.tool_calls())
        self.assertSecondRunQuiet(["gh"])

    def test_gh_yes_on_dnf(self):
        self.use_dnf()
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "gh")
        calls = [c for c in self.installs("dnf") if has_tokens(c, "gh")]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertIn("-y", calls[0].split())
        self.assertSecondRunQuiet(["gh"])

    def test_node_yes_on_apt_installs_the_lts_tarball_into_local(self):
        self.use_apt()
        self.sb.serve_node()
        result = self.offer(["node"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "node")
        requests = self.sb.web_requests()
        self.assertIn(self.sb.NODE_BASE + "SHASUMS256.txt", requests)
        self.assertIn(self.sb.NODE_BASE + "node-v24.99.0-linux-x64.tar.gz", requests)
        self.assertEqual([c for c in self.installs("apt-get") if "nodejs" in c], [])
        for tool in ("node", "npm", "npx"):
            self.assertTrue((self.local_bin() / tool).is_file(), tool)
        self.assertNotIn("'npx' is not on PATH", result.output)
        self.assertSecondRunQuiet(["node"], extra_dirs=[self.local_bin()])

    def test_node_yes_on_dnf_installs_the_package(self):
        self.use_dnf()
        result = self.offer(["node"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "node")
        self.assertEqual(len([c for c in self.installs("dnf") if has_tokens(c, "nodejs")]), 1, self.sb.tool_calls())
        self.assertEqual(self.sb.web_requests(), [])
        self.assertNotIn("'npx' is not on PATH", result.output)
        self.assertSecondRunQuiet(["node"])

    def test_a_bad_node_download_leaves_nothing_on_path(self):
        self.use_apt()
        for label, kwargs in (("wrong checksum", {"checksum": False}), ("cut transfer", {"partial": True}),
                              ("tarball missing", {"tarball": False})):
            with self.subTest(label):
                self.sb.serve_node(**kwargs)
                before = len(self.sb.web_requests())
                result = self.offer(["node"], "y\n")
                self.assertOk(result)
                self.assertIn(self.sb.NODE_BASE + "SHASUMS256.txt", self.sb.web_requests()[before:])
                for tool in ("node", "npm", "npx"):
                    self.assertFalse((self.local_bin() / tool).exists(), tool)
                self.assertTrue(warned_about(result, "node"), result)
                self.assertIn("Done with", result.output)

    def test_pyright_yes_installs_it_with_npm_under_local(self):
        self.sb.fake_tool("npm")
        result = self.offer(["pyright"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "pyright")
        calls = [c for c in calls_of(self.sb.tool_calls(), "npm") if "install" in c.split()]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertTrue(has_tokens(calls[0], "pyright") and (has_tokens(calls[0], "-g") or has_tokens(calls[0], "--global")),
                        calls[0])
        self.assertTrue(npm_prefix(calls[0]) and same_dir(npm_prefix(calls[0]), self.sb.home / ".local"), calls[0])
        self.assertTrue((self.local_bin() / "pyright-langserver").is_file())
        self.assertNotIn("'pyright-langserver' is not on PATH", result.output)
        self.assertSecondRunQuiet(["pyright"], extra_dirs=[self.local_bin()])

    def test_dotnet_yes_on_apt_installs_the_sdk_then_csharp_ls(self):
        self.use_apt()
        result = self.offer(["dotnet"], "y\ny\n")
        self.assertOk(result)
        self.assertPromptedFor(result, "dotnet", allow=("csharp",))
        self.assertEqual(len([c for c in self.installs("apt-get") if has_tokens(c, "-y", "dotnet-sdk-10.0")]), 1,
                         self.sb.tool_calls())
        self.assert_csharp_ls_installed(result)
        self.assertSecondRunQuiet(["dotnet"], extra_dirs=[self.sb.home / ".dotnet" / "tools"])

    def test_dotnet_yes_on_dnf_installs_the_sdk_then_csharp_ls(self):
        self.use_dnf()
        result = self.offer(["dotnet"], "y\ny\n")
        self.assertOk(result)
        self.assertEqual(len([c for c in self.installs("dnf") if has_tokens(c, "-y", "dotnet-sdk-10.0")]), 1,
                         self.sb.tool_calls())
        self.assert_csharp_ls_installed(result)

    def assert_csharp_ls_installed(self, result):
        calls = self.sb.tool_calls()
        tool = [c for c in calls_of(calls, "dotnet") if has_tokens(c, "tool", "install")]
        self.assertEqual(len(tool), 1, calls)
        self.assertTrue(has_tokens(tool[0], "csharp-ls", "0.28.0") and (has_tokens(tool[0], "-g") or has_tokens(tool[0], "--global")),
                        tool[0])
        self.assertTrue((self.sb.home / ".dotnet" / "tools" / "csharp-ls").is_file())
        self.assertNotIn("'csharp-ls' is not on PATH", result.output)

    def test_csharp_ls_yes_with_the_sdk_installed_runs_only_the_dotnet_tool(self):
        self.sb.fake_tool("dotnet")
        result = self.offer(["csharp"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "csharp")
        self.assert_csharp_ls_installed(result)

    def test_deno_yes_installs_unzip_first_then_runs_denos_installer_without_prompts(self):
        self.use_apt()
        self.sb.serve_deno()
        result = self.offer(["deno", "unzip"], "y\ny\n")
        self.assertOk(result)
        self.assertPromptedFor(result, "deno", allow=("unzip",))
        self.assertIn("https://deno.land/install.sh", self.sb.web_requests())
        calls = self.sb.tool_calls()
        unzip = [c for c in self.installs("apt-get") if has_tokens(c, "unzip")]
        script = [c for c in calls if re.match(r"script:deno CI=1 .*--no-modify-path", c)]
        self.assertEqual((len(unzip), len(script)), (1, 1), calls)
        self.assertLess(calls.index(unzip[0]), calls.index(script[0]))
        self.assertTrue((self.sb.home / ".deno" / "bin" / "deno").is_file())
        self.assertSecondRunQuiet(["deno", "unzip"], extra_dirs=[self.sb.home / ".deno" / "bin"])

    def test_deno_yes_on_dnf_with_unzip_installed_installs_no_package(self):
        self.use_dnf()
        self.sb.fake_tool("unzip")
        self.sb.serve_deno()
        result = self.offer(["deno"], "y\n")
        self.assertOk(result)
        self.assertPrompted(result, "deno")
        calls = self.sb.tool_calls()
        self.assertEqual([c for c in calls if c.split()[0] in ("dnf", "sudo")], [], calls)
        self.assertEqual(len([c for c in calls if re.match(r"script:deno CI=1 .*--no-modify-path", c)]), 1, calls)

    def test_python_is_python3_is_installed_on_apt_without_a_prompt(self):
        self.use_apt()
        result = self.offer([], "", env=self.sb.env_without("python"))
        self.assertOk(result)
        self.assertEqual(prompts(result), [], result)
        calls = [c for c in self.installs("apt-get") if has_tokens(c, "-y", "python-is-python3")]
        self.assertEqual(len(calls), 1, self.sb.tool_calls())
        self.assertIn("python resolves: Python ", result.output)

    def test_no_to_every_offer_installs_nothing(self):
        self.use_apt()
        self.sb.serve_claude()
        self.sb.serve_deno()
        self.sb.serve_node()
        result = self.offer(list(EVERY_OFFER), "n\n" * 12)
        self.assertOk(result)
        for key in ("claude", "gh", "node", "dotnet", "deno"):
            self.assertTrue(any(re.search("(?i)" + OFFER_NAMES[key], n) for n in prompts(result)), (key, result))
        self.assertEqual(self.sb.tool_calls(), [])
        self.assertEqual(self.sb.web_requests(), [])
        self.assertIn("Done", result.output)

    def test_yes_to_every_offer_then_a_second_run_changes_nothing(self):
        self.use_apt()
        self.sb.serve_claude()
        self.sb.serve_deno()
        self.sb.serve_node()
        self.sb.fake_tool("unzip")
        result = self.offer(list(EVERY_OFFER), "y\n" * 12)
        self.assertOk(result)
        calls = self.sb.tool_calls()
        self.assertEqual(len([c for c in self.installs("apt-get") if has_tokens(c, "gh")]), 1, calls)
        self.assertEqual(len([c for c in self.installs("apt-get") if has_tokens(c, "dotnet-sdk-10.0")]), 1, calls)
        self.assertEqual(len([c for c in calls_of(calls, "npm") if has_tokens(c, "install", "pyright")]), 1, calls)
        self.assertEqual(len([c for c in calls_of(calls, "dotnet") if has_tokens(c, "tool", "install", "csharp-ls")]), 1, calls)
        self.assertEqual(len([c for c in calls if c.startswith("script:deno CI=1")]), 1, calls)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        for program in ("pyright-langserver", "csharp-ls", "npx"):
            self.assertNotIn("'%s' is not on PATH" % program, result.output)
        self.assertSecondRunQuiet(list(EVERY_OFFER) + ["unzip"], extra_dirs=[
            self.local_bin(), self.sb.home / ".deno" / "bin", self.sb.home / ".dotnet" / "tools"])

    def test_without_a_package_manager_the_command_is_printed_and_the_run_goes_on(self):
        self.sb.serve_claude()
        result = self.offer(["claude", "gh"], "y\ny\n")
        self.assertOk(result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertEqual([c for c in self.sb.tool_calls() if not c.startswith("script:")], [])
        self.assertTrue(any("gh" in line.lower() and "install" in line.lower() for line in lines_without_prompts(result)),
                        result)

    def test_non_root_without_sudo_prints_the_command_and_installs_nothing(self):
        self.sb.fake_tool("apt-get")
        self.sb.serve_claude()
        result = self.offer(["claude", "gh"], "y\ny\n")
        self.assertOk(result)
        self.assertIn("plugin install beta@extra-market", self.sb.claude_calls())
        self.assertEqual(self.installs("apt-get"), [])
        self.assertTrue(any("gh" in line.lower() and "install" in line.lower() for line in lines_without_prompts(result)),
                        result)

    def test_root_installs_without_sudo(self):
        self.sb.linux(uid=0)
        self.sb.fake_tool("apt-get")
        result = self.offer(["gh"], "y\n")
        self.assertOk(result)
        self.assertEqual(len([c for c in self.installs("apt-get") if has_tokens(c, "gh")]), 1, self.sb.tool_calls())
        self.assertEqual(calls_of(self.sb.tool_calls(), "sudo"), [])

    def test_package_installs_do_not_read_the_answers_typed_for_prompts(self):
        self.use_apt()
        result = self.offer(["gh"], "y\nleft-over answer\nanother one\n")
        self.assertOk(result)
        reads = [r for r in self.sb.stdin_reads() if r[0] == "apt-get"]
        self.assertTrue(reads, self.sb.stdin_reads())
        self.assertEqual([r for r in reads if r[1] != 0], [])

    # --- hostile: closed stdin, a failing download in a pipe, a home with a space ---
    def test_closed_stdin_takes_the_default_yes(self):
        self.use_apt()
        result = self.offer(["gh"], close_stdin=True, timeout=60)
        self.assertOk(result)
        self.assertEqual(len(self.installed_gh_calls()), 1, result)

    def test_a_failed_download_piped_into_a_shell_is_not_reported_as_installed(self):
        self.use_apt()
        self.sb.fake_tool("unzip")
        result = self.offer(["deno"], "y\n")   # deno.land isn't served: curl fails, the empty script exits 0
        self.assertOk(result)
        self.assertIn("https://deno.land/install.sh", self.sb.web_requests())
        self.assertFalse((self.sb.home / ".deno" / "bin" / "deno").exists())
        self.assertNotRegex(result.output, r"Installed[^\n]*deno")
        self.assertTrue(warned_about(result, "deno"), result)
        self.assertIn("Done with", result.output)

    def test_a_home_with_a_space_gets_node_and_pyright(self):
        self.start(h.Sandbox(spaced=True))
        self.use_apt()
        self.sb.serve_node()
        result = self.offer(["node", "pyright"], "y\ny\n")
        self.assertOk(result)
        self.assertEqual(len(prompts(result)), 2, result)
        for tool in ("node", "npm", "npx", "pyright", "pyright-langserver"):
            self.assertTrue((self.local_bin() / tool).is_file(), tool)
        for program in ("pyright-langserver", "npx"):
            self.assertNotIn("'%s' is not on PATH" % program, result.output)


class CmpAbsentTests(unittest.TestCase):
    def test_settings_restore_does_not_need_cmp(self):
        if h.interpreter_command("sh") is None:
            self.skipTest("no sh interpreter")
        sb = h.Sandbox()
        self.addCleanup(sb.cleanup)
        sb.make_remote()
        sb.fake_claude(plugins=["alpha@claude-plugins-official"])
        env = sb.env_without("cmp")
        first = sb.run("sh", "--yes", env=env)
        self.assertEqual(first.returncode, 0, first)
        self.assertIn("Restored settings.json", first.output)   # the fake CLI rewrote it
        second = sb.run("sh", "--yes", env=env)
        self.assertEqual(second.returncode, 0, second)
        self.assertNotIn("Restored", second.output)             # nothing changed it


class StaticChecks(unittest.TestCase):
    def test_readme_starts_with_the_distro_commands_and_drops_the_by_hand_steps(self):
        text = (h.REPO_ROOT / "README.md").read_text(encoding="utf-8")
        first_block = re.search(r"```[a-z]*\n(.*?)```", text, re.DOTALL).group(1)
        self.assertIn("sudo apt update && sudo apt install -y git curl", first_block)
        self.assertIn("sudo dnf install -y git", first_block)
        self.assertNotIn("You need [Claude Code]", text)
        self.assertNotIn("| Program | Needed for | Install |", text)
        self.assertNotIn("npm install -g pyright", text)

    def test_readme_says_the_machine_wide_windows_installs_ask_for_admin(self):
        text = (h.REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("never needs admin", text)
        self.assertIn("UAC", text)

    def test_install_ps1_is_ascii_lf_without_bom(self):
        data = (h.REPO_ROOT / "install.ps1").read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"), "install.ps1 has a BOM")
        self.assertEqual([i for i, b in enumerate(data) if b > 0x7F], [], "non-ASCII bytes in install.ps1")
        self.assertNotIn(b"\r", data)
        self.assertIn(b"#Requires -Version 5", data)

    def test_install_sh_parses_and_is_lf(self):
        data = (h.REPO_ROOT / "install.sh").read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.startswith(b"#!/usr/bin/env sh\n"))
        prefix = h.interpreter_command("sh")
        if prefix is None:
            self.skipTest("no sh interpreter")
        proc = subprocess.run(prefix + ["-n", str(h.REPO_ROOT / "install.sh").replace("\\", "/")],
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
