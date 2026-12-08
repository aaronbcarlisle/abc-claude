#!/usr/bin/env python3
"""
Lint hook (PostToolUse, Edit and Write tools).

Runs the edited file's repo linter on that one file and feeds its findings back
to Claude, so blind excepts and similar rules are fixed in the same turn:

- `*.py`: `ruff check`, when the repo root has `ruff.toml`, `.ruff.toml` or a
  `[tool.ruff` table in `pyproject.toml`.
- C and C++ sources and headers: `clang-tidy -p <dir>`, when the repo root has
  `.clang-tidy` and `compile_commands.json` sits in the root or `build/`.

Repos without that config, and machines without the tool, are skipped. Exit 2
feeds stderr back to Claude (the edit itself already happened). Silent on any
error, so it never blocks work.

Tests: python -m unittest discover -s tests (from the repo root)
"""

import json
import os
import shutil
import subprocess
import sys

CPP_EXTS = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp")


def repo_root(path):
    proc = subprocess.run(["git", "-C", os.path.dirname(path), "rev-parse", "--show-toplevel"],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    return proc.stdout.strip() if proc.returncode == 0 else None


def has_ruff_config(root):
    if os.path.isfile(os.path.join(root, "ruff.toml")) or os.path.isfile(os.path.join(root, ".ruff.toml")):
        return True
    pyproject = os.path.join(root, "pyproject.toml")
    if not os.path.isfile(pyproject):
        return False
    with open(pyproject, encoding="utf-8", errors="replace") as f:
        return "[tool.ruff" in f.read()


def compile_db_dir(root):
    for folder in (root, os.path.join(root, "build")):
        if os.path.isfile(os.path.join(folder, "compile_commands.json")):
            return folder
    return None


def lint_command(path, root):
    """The command that lints `path`, or None when its repo or machine isn't set up for it."""
    if path.endswith(".py") and has_ruff_config(root) and shutil.which("ruff"):
        return ["ruff", "check", "--quiet", path]
    if path.endswith(CPP_EXTS) and os.path.isfile(os.path.join(root, ".clang-tidy")) and shutil.which("clang-tidy"):
        db = compile_db_dir(root)
        if db:
            return ["clang-tidy", "--quiet", "-p", db, path]
    return None


def main():
    try:
        data = json.load(sys.stdin)
        path = (data.get("tool_input") or {}).get("file_path", "")
        if not path or not os.path.isfile(path):
            return 0
        path = os.path.abspath(path)
        root = repo_root(path)
        cmd = root and lint_command(path, root)
        if not cmd:
            return 0
        proc = subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=110)
        findings = proc.stdout.strip()
        # clang-tidy exits 0 on warnings unless the config promotes them, so its output decides.
        if proc.returncode != 0 or (cmd[0] == "clang-tidy" and "warning:" in findings):
            sys.stderr.write("lint_edit hook: %s reports problems in %s. Fix them:\n%s\n"
                             % (cmd[0], path, findings or proc.stderr.strip()))
            return 2
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
