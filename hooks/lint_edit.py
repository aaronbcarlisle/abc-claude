#!/usr/bin/env python3
"""
Lint hook (PostToolUse, Edit and Write tools).

Runs the edited file's linter on that one file and feeds back the findings on
lines the working tree changed, so blind excepts and similar rules are fixed in
the same turn without dragging in a file's older problems:

- `*.py`: `ruff check`, when `ruff.toml`, `.ruff.toml` or a `pyproject.toml`
  with a `[tool.ruff` table sits in the file's folder or one above it, up to the
  repo root.
- C and C++ sources: `clang-tidy -p <dir>`, when `.clang-tidy` sits in the
  file's folder or above, and `compile_commands.json` in the repo root or
  `build/`. Headers are skipped: the compile database has no entries for them.

Repos without that config, and machines without the tool, are skipped. Exit 2
feeds stderr back to Claude (the edit itself already happened). Any other
failure prints its traceback and exits 0, so it never blocks work.

Tests: python -m unittest discover -s tests (from the repo root)
"""

import json
import os
import re
import shutil
import subprocess
import sys
import traceback

CPP_SOURCES = (".c", ".cc", ".cpp", ".cxx")
FINDING = re.compile(r"^(.*?):(\d+):\d+: ")


def run(cmd, cwd, timeout):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def repo_root(path):
    proc = run(["git", "-C", os.path.dirname(path), "rev-parse", "--show-toplevel"], None, 10)
    return os.path.normpath(proc.stdout.strip()) if proc.returncode == 0 else None


def find_up(path, root, is_config):
    """True when `is_config(folder)` holds for the file's folder or any folder above it, up to `root`."""
    folder = os.path.dirname(path)
    while True:
        if is_config(folder):
            return True
        if os.path.normcase(folder) == os.path.normcase(root) or os.path.dirname(folder) == folder:
            return False
        folder = os.path.dirname(folder)


def is_ruff_config(folder):
    if os.path.isfile(os.path.join(folder, "ruff.toml")) or os.path.isfile(os.path.join(folder, ".ruff.toml")):
        return True
    pyproject = os.path.join(folder, "pyproject.toml")
    if not os.path.isfile(pyproject):
        return False
    with open(pyproject, encoding="utf-8", errors="replace") as f:
        return "[tool.ruff" in f.read()


def lint_command(path, root):
    """The command that lints `path`, or None when its repo or machine isn't set up for it."""
    if path.endswith(".py") and find_up(path, root, is_ruff_config):
        ruff = shutil.which("ruff")
        if ruff:
            return [ruff, "check", "--quiet", "--force-exclude", "--output-format=concise", path]
    if path.endswith(CPP_SOURCES) and find_up(path, root, lambda d: os.path.isfile(os.path.join(d, ".clang-tidy"))):
        tidy = shutil.which("clang-tidy")
        db = next((d for d in (root, os.path.join(root, "build"))
                   if os.path.isfile(os.path.join(d, "compile_commands.json"))), None)
        if tidy and db:
            return [tidy, "--quiet", "-p", db, path]
    return None


def changed_lines(path, root):
    """Line numbers the working tree changed in `path` against HEAD, or None for an untracked file (all new)."""
    if run(["git", "ls-files", "--error-unmatch", "--", path], root, 10).returncode != 0:
        return None
    diff = run(["git", "diff", "-U0", "HEAD", "--", path], root, 10)
    if diff.returncode != 0:  # no commits yet
        return None
    lines = set()
    for start, count in re.findall(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff.stdout, re.M):
        lines.update(range(int(start), int(start) + int(count or 1)))
    return lines


def same_file(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def findings_on(output, path, root, lines):
    """The finding lines in `output` that point at `path` on one of `lines` (any line when `lines` is None)."""
    kept = []
    for line in output.splitlines():
        m = FINDING.match(line)
        if m and same_file(os.path.join(root, m.group(1)), path) and (lines is None or int(m.group(2)) in lines):
            kept.append(line)
    return kept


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
        output = run(cmd, root, 60).stdout
        findings = findings_on(output, path, root, changed_lines(path, root))
        if findings:
            sys.stderr.write("lint_edit hook: %s reports problems on lines you changed in %s. Fix them:\n%s\n"
                             % (os.path.basename(cmd[0]), path, "\n".join(findings)))
            return 2
    except Exception:  # noqa: BLE001 - a hook must never block the edit; report and move on
        traceback.print_exc()
    return 0


if __name__ == "__main__":
    sys.exit(main())
