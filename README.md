# abc-claude

Claude Code user configuration (`~/.claude`) with idempotent installers for Windows, Linux and macOS. It holds the global rules, skills, agents, hooks, statusline, settings and plugin set, so every machine runs the same setup.

The repo *is* `~/.claude`. A whitelist `.gitignore` tracks only the shared config. What Claude Code owns there (`projects/`, `plugins/`, sessions, history, credentials) stays untracked, and the installer never touches it. Edit and push from one machine; pull on the others.

> **Before you run it:** the installer installs missing packages (git, python, and ffmpeg and yt-dlp for the `watch` plugin), offers the other programs it needs, and turns `~/.claude` into a git working tree. It backs up every file it replaces first, to `<path>.bak.<yyyyMMddHHmmss>`. Close running Claude Code sessions before you start: they can hold files open.

## Install

On a new Linux machine, get git and curl first:

```sh
sudo apt update && sudo apt install -y git curl   # Debian, Ubuntu
sudo dnf install -y git                           # Fedora
```

The installer does the rest. It asks `Install <name>? (y/n) [y]` before it installs Claude Code, gh, Node.js, pyright, the .NET 10 SDK, csharp-ls or deno; Enter means yes. Afterwards, sign in with `claude` and `gh auth login`.

### Download and inspect

Windows (PowerShell):

```powershell
iwr -useb https://raw.githubusercontent.com/aaronbcarlisle/abc-claude/master/install.ps1 -OutFile abc-claude-install.ps1
notepad abc-claude-install.ps1
powershell -ExecutionPolicy Bypass -File abc-claude-install.ps1
```

Unix: Linux, macOS, or Git Bash on Windows, including Git Bash inside WezTerm:

```sh
curl -fsSL https://raw.githubusercontent.com/aaronbcarlisle/abc-claude/master/install.sh -o abc-claude-install.sh
less abc-claude-install.sh
sh abc-claude-install.sh
```

### Clone first

```sh
git clone https://github.com/aaronbcarlisle/abc-claude.git ~/src/abc-claude
sh ~/src/abc-claude/install.sh
```

With a clone you already have, update its `master` first: run `git checkout master`, then `git pull --ff-only`. The installer always installs the clone's local `master` branch, even when another branch is checked out.

That's the Unix form. In PowerShell, run `powershell -ExecutionPolicy Bypass -File <dir>\install.ps1` instead. The installer adopts the committed work on the clone's `master` into `~/.claude` and sets `origin` to the clone's `origin`. Uncommitted edits in the clone aren't carried over. Delete the clone afterwards.

### Other programs

`gh`, signed in with `gh auth login`, is for `/land`, `/finalize-stack`, the PR review loop, the merge check in `hooks/bash_guard.py` and `post_merge_cleanup.py`. The plugins' programs are in step 7 below.

It doesn't check these: `ruff` and `clang-tidy` for `hooks/lint_edit.py`, which skips a tool that's missing, and PowerShell 7.2 or later (`pwsh`) for `scripts/autopilot.ps1`.

## What it does

Each offer below asks `Install <name>? (y/n) [y]` only when the program isn't on PATH; Enter, end of input and `--yes` (`-Yes`) mean yes. A declined or failed install is one warning that names the command to run, and the run goes on; so is a package the installer can't install (no package manager it knows, or not root and no `sudo`). `~/.local/bin` and `~/.dotnet/tools` (and `~/.deno/bin` outside Windows) go on PATH for the installer's own run only, so a program installed there is found in the same run and by the next one. The installer never edits a profile or the registry PATH: when it installs into one of these directories and the directory wasn't on PATH when the run started, it ends by naming it and saying how to add it (the `export PATH=...` line for `~/.bashrc`, which abc-bash's `.bashrc` already has; on Windows, your user Path, if Anthropic's installer didn't add it).

1. **Dependencies:** installs git and python if they're missing, and `python-is-python3` on apt systems that only have `python3`. It needs git 2.28 or later (for `git init -b`); upgrade an older git first. On Windows it tries winget (`--scope user`), then choco, then scoop. Elsewhere it uses the first of apt-get, dnf, yum, pacman, zypper, apk, brew and port that it finds. On Windows git and python install for your user alone, while gh, Node.js and the .NET SDK use machine-wide installers that ask for admin (a UAC prompt); on Linux it uses `sudo` unless you're root. Then it offers `gh` (winget `GitHub.cli`, or the system package).
2. **Source:** the checkout it runs from, if that's an abc-claude checkout; otherwise `ABC_CLAUDE_REPO`.
3. **Bootstrap** `~/.claude` (or `CLAUDE_CONFIG_DIR`), depending on what's there:
   - **Nothing:** clones the repo.
   - **An abc-claude checkout:** restores missing tracked files, then runs `git pull --ff-only` if no tracked file is modified. With local changes, or local commits it can't fast-forward past, it leaves the checkout as-is, unless you pass `--force` (`-Force`).
   - **A git repo with another origin:** exits 1 and changes nothing.
   - **A folder that isn't a git repo:** adopts it in place. Files that differ from the repo are backed up, then the tracked files are written. Files that exist only locally are listed, so you can commit or delete them.
4. **Machine-local:** creates the untracked `rules/local.md` from `templates/local.md`, after asking for a machine label and whether admin rights or Developer Mode are available. It also sets this repo's git `user.name` and `user.email`.
5. **Checks:** reports any managed (policy) settings file and the keys in it that affect this config. Checks that `python` resolves from bash.
6. **Plugin sync:** offers Claude Code if `claude` is missing, from its official installer (`claude.ai/install.sh`, or `install.ps1` on Windows, which Git Bash runs in a child PowerShell). Then it adds the marketplaces in `extraKnownMarketplaces` and installs each plugin in `enabledPlugins` that's missing. That includes plugins set to `false`, since `settings.json` keeps their on/off state. Plugins that are installed but not listed are reported, except the ones built into Claude Code.
7. **Plugin tools:** offers the programs the enabled plugins need:
   - Node.js (`npx`), for `chrome-devtools-mcp` and `pyright-lsp`: winget `OpenJS.NodeJS.LTS` on Windows; on apt systems the Node.js 24 LTS tarball from nodejs.org (`latest-v24.x`), checked against its `SHASUMS256.txt` and unpacked into `~/.local` (apt's Node.js is too old); elsewhere the system package.
   - pyright, for `pyright-lsp`: npm, into `~/.local` on Linux.
   - The .NET 10 SDK, then `csharp-ls` 0.28.0 as a global dotnet tool, for `csharp-lsp` (the latest csharp-ls needs a newer SDK).

   For the `watch` plugin ([claude-video](https://github.com/bradautomates/claude-video)), if it's enabled, it installs `ffmpeg` and `yt-dlp` and offers `deno`, which yt-dlp needs for YouTube. Windows uses the package managers from step 1 (`install.sh` in Git Bash uses winget only); macOS uses brew; Linux uses the system package manager for ffmpeg, `pipx` for yt-dlp and deno.land's installer for deno (with `unzip`, which it needs). Then it warns about any program an enabled plugin still lacks. Open a new terminal afterwards: packages installed system-wide are on PATH there, and the summary names any user directory you may still need to add.
8. **Summary:** the backups made, local-only files and the warning count.

Re-running is safe: on a clean checkout it changes nothing.

## Flags and environment

| sh | PowerShell | Effect |
|---|---|---|
| `--yes` | `-Yes` | Non-interactive: take every default. |
| `--prune` | `-Prune` | For each installed plugin that isn't in `enabledPlugins`, ask whether to uninstall it. Under `--yes` it only reports. |
| `--force` | `-Force` | Make an existing abc-claude checkout match the repo, even with local changes. Each modified tracked file is first backed up to `<path>.bak.<yyyyMMddHHmmss>` and listed in the summary. Commits on `master` that aren't on `origin/master` are kept on a branch `backup/<yyyyMMddHHmmss>`. Then `master` is fetched and hard-reset to `origin/master`. Untracked files, such as `rules/local.md`, credentials and history, are never touched, unless the repo now tracks one with other content: that one is backed up too. If the remote can't be reached, nothing changes. It doesn't apply to a run from the target checkout itself, and a git repo with another origin still exits 1. Off by default. |
| `--help` | `-Help` | Print usage. |

| Variable | Default | Meaning |
|---|---|---|
| `ABC_CLAUDE_REPO` | `https://github.com/aaronbcarlisle/abc-claude.git` | Repo to clone or fetch from when not run from a checkout. |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Target directory. The tracked `settings.json` commands assume `~/.claude`, so the installer warns when this points elsewhere. |
| `ABC_CLAUDE_MANAGED_PATHS` | the platform's policy path | Test only: `;`-separated managed-settings paths to check. |

The exit code is 1 on a fatal error and 0 otherwise, including runs with warnings.

## Day to day

- `git status` in `~/.claude` shows only meaningful changes. `/config`, `/model` and `/plugin` edit `settings.json`; commit those changes or discard them.
- Notes that hold only on one machine go in `rules/local.md`, which is untracked and loads automatically. Facts that hold everywhere go in `rules/` or `CLAUDE.md`.
- Auto-memory (`projects/*/memory/`) stays per machine.
- Secrets never go in tracked files.

## Automation

- `/pickup` starts a session from the project's `SESSION_HANDOFF.md`: it checks the recorded state against git, then continues with the next task. `/handoff` writes that file at the end of a session; `/handoff log` adds one progress line after a task.
- `/land` runs the gates, then `/simplify` and one `/code-review --fix` unless the change is docs or config only or under 20 lines. Then it opens a non-draft PR, or pushes to the branch's PR if one is already open and not a draft. The land loop (pr-review-loop in land mode) works through the review feedback and squash-merges the PR once it's clean.
- `/finalize-stack` (owner-invoked) finishes a stack of PRs. It triages every PR's review feedback in parallel and asks the owner's rulings in one batch. Then it restacks onto the default branch with `--force-with-lease` pushes, squash-merges bottom-up and runs the post-merge cleanup.
- To opt a PR out of the auto-merge, open it with `--draft` or give it the `no-automerge` label.
- `python ~/.claude/scripts/post_merge_cleanup.py --repo . --here [--test CMD] [--dry-run]` deletes merged branches and their clean worktrees. It fast-forwards the default branch only in a clean main checkout that's on that branch and has no other live session. It runs `--test` only after that pull, and it logs to `SESSION_HANDOFF.md` only when that file exists. The land loop runs it after each merge.
- `hooks/pr_created.py`: after a non-draft `gh pr create` outside `/land`, it tells Claude to hand the PR to the land loop.
- `rules/model-tiers.md`: which model and effort fits which work (planning and review: Fable xhigh; debugging, migrations, refactors: Opus xhigh; implementation: Sonnet high; renames and sweeps: Haiku), with the keywords for each.
- `hooks/model_advisor.py`: before Claude starts on a prompt, sorts it into a tier by the workflow it names (`superpowers:brainstorming`, `subagent-driven`), else by the keywords in `rules/model-tiers.md`, and says when the session's model or effort differs. It ignores task notifications and slash commands except `/pickup`. It blocks only the session's first prompt, and only when the model is two or more tiers off; resend the prompt unchanged to go ahead anyway. Otherwise it shows a one-line note, once per suggestion per session. `MODEL_ADVISOR=off` silences it.
- `hooks/bash_guard.py`: blocks a push to the default branch, a plain force-push (`--force-with-lease` is fine), a merge while the PR's checks are red or pending, heredoc file writes and AI attribution.
- `hooks/session_start.py`: at session start, resume and compaction, prints the head and newest Progress Log lines of the project's `SESSION_HANDOFF.md`, if there is one.
- `hooks/context_budget.py`: when the session's context reaches 250k and again at 400k tokens, tells Claude to finish the task in progress and hand off.
- `hooks/line_endings.py`: after an Edit or Write, flags CRLF left in a file whose `.gitattributes` eol is `lf`.
- `hooks/lint_edit.py`: after an Edit or Write, runs `ruff check` on a `.py` file or `clang-tidy` on a C or C++ source and feeds back the findings on lines the working tree changed. It runs only where the config is found from the file's folder up to the repo root (`ruff.toml`, `.ruff.toml` or `[tool.ruff` in `pyproject.toml`; `.clang-tidy`, plus `compile_commands.json` in the root or `build/`) and the tool is on PATH. Headers are skipped.
- `rules/code-style.md`, `rules/python.md`, `rules/cpp.md`: code-shape rules (simplest code, no speculative abstraction, let errors propagate, short comments). The language files load only when Claude touches a matching file.
- `hooks/stop_guard.py`: it blocks the first stop whose whole final message is "No response requested" (how a turn dies right after a skill loads). A second stop in the same chain goes through.
- `agents/implementer.md` implements one planned task with its tests; `agents/test-author.md` writes the failing tests for it first.
- `status_line.py`: the statusline. It shows the model, repo and branch, context size, cache hit rate and usage limits.
- `pwsh ~/.claude/scripts/autopilot.ps1 -Repo <path> [-MaxRuns 6] [-MaxTurns 200] [-BudgetUsd 25] [-Model opus]` continues a phase overnight in headless runs while the repo's `SESSION_HANDOFF.md` says `Autopilot: continue`, and refuses while a live session is in that checkout. Logs go to `~/.claude/state/autopilot/`.

## Tests

```sh
python -m unittest discover -s tests
```

The suite covers:
- the hooks, the scripts and the statusline
- a portability lint: no home paths or token-like strings in tracked files
- the installer scenarios. Each one runs `install.sh` (Git Bash on Windows, `sh` elsewhere) and `install.ps1` (Windows PowerShell 5.1 and pwsh, on Windows) against a temp bare repo, a temp `CLAUDE_CONFIG_DIR`, a fake `claude` and fake package managers, with no network. Missing interpreters are skipped.

GitHub Actions runs the suite on `windows-latest` and `ubuntu-latest` for every PR.
