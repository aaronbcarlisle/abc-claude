#!/usr/bin/env sh
# ============================================================================
# abc-claude - installer for Linux, macOS and Git Bash on Windows
#
# Download it, inspect it, then run it:
#   curl -fsSL https://raw.githubusercontent.com/aaronbcarlisle/abc-claude/master/install.sh -o abc-claude-install.sh
#   less abc-claude-install.sh   # review before running
#   sh abc-claude-install.sh [--yes] [--prune] [--force]
# Or run it from a clone: git clone https://github.com/aaronbcarlisle/abc-claude.git <dir>; sh <dir>/install.sh
#
# Idempotent and safe to re-run. It will:
#   1. Install missing dependencies (git, python) with your package manager,
#      and offer gh.
#   2. Find the source: the checkout it runs from, or ABC_CLAUDE_REPO.
#   3. Make ~/.claude (or $CLAUDE_CONFIG_DIR) a working tree of the repo,
#      backing up any file it replaces to <path>.bak.<yyyyMMddHHmmss>.
#      An existing checkout with local changes is left as-is unless --force:
#      then modified files are backed up, local commits are kept on a branch
#      backup/<yyyyMMddHHmmss>, and master is reset to origin/master.
#      Untracked files are never touched, unless the repo now tracks them.
#   4. Create rules/local.md and set this repo's git identity.
#   5. Report managed settings and check that python resolves.
#   6. Offer Claude Code, then install the marketplaces and plugins listed in
#      settings.json.
#   7. Offer the programs the enabled plugins need, install the media tools
#      the watch plugin needs, and warn about what is still missing.
# ============================================================================

set -eu
# With stdin closed, the pipe of a $(ask ...) would take fd 0 and its read would wait forever.
[ -e /dev/fd/0 ] || exec </dev/null

DEFAULT_REPO="https://github.com/aaronbcarlisle/abc-claude.git"
REPO_URL="${ABC_CLAUDE_REPO:-$DEFAULT_REPO}"
STAMP=$(date +%Y%m%d%H%M%S)
TAB=$(printf '\t')
CR=$(printf '\r')
NL='
'
YES=0
PRUNE=0
FORCE=0
WARNINGS=0
BACKUPS=""
PY=""
LOCAL_SRC=""
FETCH_URL=""
ORIGIN_URL=""
TARGET=""

# --- pretty logging ---------------------------------------------------------
info() { printf '\033[0;32m[abc-claude]\033[0m %s\n' "$1"; }
warn() { WARNINGS=$((WARNINGS + 1)); printf '\033[0;33m[abc-claude]\033[0m %s\n' "$1" >&2; }
err()  { printf '\033[0;31m[abc-claude]\033[0m %s\n' "$1" >&2; }
die()  { err "$1"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

IS_WINDOWS=0
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) IS_WINDOWS=1 ;;
esac

on_path() { case ":$PATH:" in *":$1:"*) return 0 ;; esac; return 1; }

# The offered installers put programs here: on PATH before the checks, so a re-run finds them.
# Only for this run: summary() names the ones a new terminal may lack.
START_PATH=$PATH
NEW_PATH_DIRS=""
USER_BIN_DIRS=$HOME/.dotnet/tools:$HOME/.deno/bin:$HOME/.local/bin
set -f; old_ifs=$IFS; IFS=:
for dir in $USER_BIN_DIRS; do
    on_path "$dir" || PATH=$dir:$PATH
done
IFS=$old_ifs; set +f
export PATH

# ask PROMPT DEFAULT - print the reply; DEFAULT under --yes, on empty input or at EOF.
ask() {
    if [ "$YES" = 1 ]; then
        printf '%s\n' "$2"
        return 0
    fi
    printf '\033[0;32m[abc-claude]\033[0m %s [%s]: ' "$1" "$2" >&2
    reply=""
    IFS= read -r reply || true
    reply=${reply%"$CR"}   # a Windows pipe ends its lines with CRLF
    if [ -n "$reply" ]; then printf '%s\n' "$reply"; else printf '%s\n' "$2"; fi
}

# offer NAME PROGRAM WHY COMMAND... - unless PROGRAM is on PATH, ask, then run COMMAND without stdin
# to install NAME. PROGRAM being found decides, since a failed download piped into a shell exits 0.
# WHY, if not empty, is the one warning for a declined or failed install.
offer() {
    if have "$2"; then return 0; fi
    offer_name=$1; offer_program=$2; offer_why=$3; shift 3
    case "$(ask "Install $offer_name? (y/n)" y)" in
        [Yy]*) ;;
        *)
            if [ -n "$offer_why" ]; then warn "$offer_why"; fi
            return 0 ;;
    esac
    "$@" </dev/null || :
    if ! have "$offer_program"; then
        warn "Could not install '$offer_name'.${offer_why:+ $offer_why}"
        return 0
    fi
    info "Installed '$offer_name'."
    note_user_dir "$offer_program"
}

# note_user_dir PROGRAM - when PROGRAM is in a user directory that wasn't on the starting PATH,
# have summary() name that directory.
note_user_dir() {
    user_dir=$(command -v "$1") || return 0
    user_dir=${user_dir%/*}
    case ":$USER_BIN_DIRS:" in
        *":$user_dir:"*)
            case ":$START_PATH:$NEW_PATH_DIRS" in
                *":$user_dir:"*) ;;
                *) NEW_PATH_DIRS="$NEW_PATH_DIRS$user_dir:" ;;
            esac ;;
    esac
}

# --- arguments --------------------------------------------------------------
usage() { printf 'Usage: sh install.sh [--yes] [--prune] [--force]\n'; }
help_text() {
    printf '  --yes    Non-interactive: take every default.\n'
    printf '  --prune  Ask whether to uninstall plugins not in settings.json.\n'
    printf '  --force  Update an existing checkout even with local changes: back up\n'
    printf '           modified files to <path>.bak.<stamp>, keep local commits on a\n'
    printf '           backup/<stamp> branch, then reset master to origin/master.\n'
    printf '           Untracked files stay as they are, unless the repo now tracks\n'
    printf '           them with other content: those are backed up too.\n'
}
for arg in "$@"; do
    case "$arg" in
        --yes|-y) YES=1 ;;
        --prune) PRUNE=1 ;;
        --force) FORCE=1 ;;
        -h|--help) usage; help_text; exit 0 ;;
        *) usage >&2; die "Unknown option: $arg" ;;
    esac
done

# --- dependencies -----------------------------------------------------------
# pkg_command PKG [ALT] - print the command that installs PKG with the first package manager
# found (ALT is the name on pacman, brew and port), with sudo when not root; fail without one.
pkg_command() {
    alt="${2:-$1}"
    as=""
    if [ "$(id -u)" -ne 0 ]; then as="sudo "; fi
    if   have apt-get; then printf '%s\n' "${as}apt-get update && ${as}apt-get install -y $1"
    elif have dnf;     then printf '%s\n' "${as}dnf install -y $1"
    elif have yum;     then printf '%s\n' "${as}yum install -y $1"
    elif have pacman;  then printf '%s\n' "${as}pacman -S --noconfirm $alt"
    elif have zypper;  then printf '%s\n' "${as}zypper install -y $1"
    elif have apk;     then printf '%s\n' "${as}apk add $1"
    elif have brew;    then printf '%s\n' "brew install $alt"
    elif have port;    then printf '%s\n' "${as}port install $alt"
    else return 1
    fi
}

# install_pkg PKG [ALT] - run pkg_command's command. Without a package manager or sudo it
# says what to run instead.
install_pkg() {
    if ! pkg_cmd=$(pkg_command "$@"); then
        err "No supported package manager found: install the '$1' package with yours."
        return 1
    fi
    case "$pkg_cmd" in
        sudo\ *)
            if ! have sudo; then
                err "There is no sudo: as root, run $(printf '%s\n' "$pkg_cmd" | sed 's/sudo //g')"
                return 1
            fi ;;
    esac
    sh -c "$pkg_cmd"
}

# install_hint WINGET_ID PKG [ALT] - the command system_install runs, for a message.
install_hint() {
    if [ "$IS_WINDOWS" = 1 ]; then printf '%s\n' "winget install --id $1 -e"; return; fi
    shift
    pkg_command "$@" || printf "your package manager's '%s' package\n" "$1"
}

# refresh_path - add what installers put on the Windows registry PATH to this shell's PATH.
refresh_path() {
    # UTF-8, not the OEM code page a pipe gets, so a non-ASCII user name survives.
    registry=$(powershell -NoProfile -Command "[Console]::OutputEncoding = [Text.Encoding]::UTF8; [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')" </dev/null | tr -d '\r') || registry=""
    if [ -z "$registry" ]; then return 0; fi
    registry=$(cygpath -u -p "$registry") || return 0
    set -f; old_ifs=$IFS; IFS=:
    for dir in $registry; do
        # An empty field (from ';;') would search the current directory.
        [ -n "$dir" ] || continue
        on_path "$dir" || PATH=$PATH:$dir
    done
    IFS=$old_ifs; set +f
}

# winget_install ID [OPTION...] - install with winget, then pick up its PATH changes even when it
# fails: it does for a package that is installed but wasn't on this shell's PATH.
winget_install() {
    id=$1; shift
    set -- winget install --id "$id" -e "$@" --source winget --accept-source-agreements --accept-package-agreements
    if ! have winget; then
        err "winget is missing: install App Installer from the Microsoft Store, then run $*"
        return 1
    fi
    if "$@"; then status=0; else status=$?; fi
    refresh_path
    return "$status"
}

# system_install WINGET_ID PKG [ALT] - winget on Windows, the system's package manager elsewhere.
system_install() {
    if [ "$IS_WINDOWS" = 1 ]; then winget_install "$1"; return; fi
    shift
    install_pkg "$@"
}

# run_script URL COMMAND... - pipe the script at URL into COMMAND once all of it has arrived.
run_script() {
    script=$(curl -fsSL "$1") || return 1
    shift
    printf '%s\n' "$script" | "$@"
}

# find_python - set PY to the first of python, python3 that runs.
find_python() {
    for candidate in python python3; do
        if have "$candidate" && "$candidate" --version >/dev/null 2>&1; then
            PY=$candidate
            return 0
        fi
    done
    # The first match may be the Microsoft Store's alias, which only says how to get Python, ahead of a
    # winget Python: one further along PATH that runs goes first.
    for candidate in python python3; do
        set -f; old_ifs=$IFS; IFS=:
        for dir in $PATH; do
            if [ -n "$dir" ] && [ -x "$dir/$candidate" ] && "$dir/$candidate" --version >/dev/null 2>&1; then
                IFS=$old_ifs; set +f
                PATH=$dir:$PATH
                PY=$candidate
                return 0
            fi
        done
        IFS=$old_ifs; set +f
    done
    return 1
}

# missing_dep NAME PKG [ALT] - install a missing required dependency or exit 1.
missing_dep() {
    info "'$1' is not installed - attempting to install it..."
    if [ "$IS_WINDOWS" = 1 ]; then
        die "Install '$1' (winget, or run install.ps1 from PowerShell), then re-run."
    fi
    install_pkg "$2" "${3:-$2}" </dev/null || die "Could not install '$1'. Install it manually and re-run."
}

install_deps() {
    if ! have git; then
        missing_dep git git
        have git || die "Could not install 'git'. Install it manually and re-run."
        info "Installed 'git'."
    fi
    if ! find_python; then
        if [ "$IS_WINDOWS" = 1 ]; then
            # python is required, so no ends the run.
            case "$(ask "Install python? (y/n)" y)" in
                [Yy]*) winget_install Python.Python.3.13 --scope user </dev/null || : ;;
                *) die "Install 'python' (winget, or run install.ps1 from PowerShell), then re-run." ;;
            esac
        else
            missing_dep python python3 python
        fi
        find_python || die "Could not install 'python'. Install it manually and re-run."
        info "Installed 'python'."
    fi
    # The hooks and the statusline run python, which Debian and Ubuntu leave to this package.
    if ! have python && have apt-get; then
        install_pkg python-is-python3 </dev/null || :
    fi
    if ! have gh; then
        offer gh gh "'gh' is not on PATH: /land, the PR review loop and the merge checks need it. Install it with: $(install_hint GitHub.cli gh)" \
            system_install GitHub.cli gh
        if have gh; then info "Sign in to GitHub with: gh auth login"; fi
    fi
}

# offer_claude - offer Claude Code from its official installer. claude.ai/install.sh exits 1 on
# Git Bash, so there the PowerShell one runs, in a child PowerShell.
offer_claude() {
    if [ "$IS_WINDOWS" = 1 ]; then
        offer "Claude Code" claude "" powershell -NoProfile -Command "irm https://claude.ai/install.ps1 | iex"
    else
        offer "Claude Code" claude "" run_script https://claude.ai/install.sh bash
    fi
}

# --- find the source --------------------------------------------------------
# posix_path PATH - Git Bash form (/c/...) of a Windows path; unchanged elsewhere.
posix_path() {
    if [ "$IS_WINDOWS" = 1 ] && have cygpath; then cygpath -u "$1"; else printf '%s\n' "$1"; fi
}

# canon_path PATH - comparable form: absolute and symlink-free when PATH exists,
# no trailing slash, lowercase on Windows.
canon_path() {
    cp_path=$(posix_path "$1")
    if [ -d "$cp_path" ]; then cp_path=$(CDPATH='' cd -- "$cp_path" && pwd -P); fi
    cp_path=${cp_path%/}
    if [ "$IS_WINDOWS" = 1 ]; then
        printf '%s\n' "$cp_path" | tr '[:upper:]' '[:lower:]'
    else
        printf '%s\n' "$cp_path"
    fi
}

same_path() { [ "$(canon_path "$1")" = "$(canon_path "$2")" ]; }

# check_source_master - exit 1 unless the local clone's master holds install.sh
# and .gitignore: clone and adopt install that branch, not the checked-out one.
check_source_master() {
    listed=$(git -C "$LOCAL_SRC" ls-tree --name-only refs/heads/master -- install.sh .gitignore 2>/dev/null) || listed=""
    if ! printf '%s\n' "$listed" | grep -Fqx install.sh || ! printf '%s\n' "$listed" | grep -Fqx .gitignore; then
        die "The clone at $LOCAL_SRC has no usable master branch (install.sh or .gitignore missing). In the clone, run: git checkout master, then git pull --ff-only."
    fi
}

# warn_source_branch - warn when the local clone's master is behind its
# origin/master, or when the clone has another branch checked out.
warn_source_branch() {
    if git -C "$LOCAL_SRC" rev-parse --verify -q refs/remotes/origin/master >/dev/null 2>&1; then
        behind=$(git -C "$LOCAL_SRC" rev-list --count refs/heads/master..refs/remotes/origin/master 2>/dev/null) || behind=0
        if [ "${behind:-0}" -gt 0 ]; then
            warn "The clone's master is behind its origin/master: installing the older commit. Run git pull --ff-only in the clone for the latest."
        fi
    fi
    branch=$(git -C "$LOCAL_SRC" symbolic-ref -q --short HEAD 2>/dev/null) || branch=""
    if [ -z "$branch" ]; then branch="a detached HEAD"; fi
    if [ "$branch" != master ]; then
        warn "The clone is on $branch, not master: only master is installed."
    fi
}

find_source() {
    script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || script_dir=""
    if [ -n "$script_dir" ]; then
        top=$(git -C "$script_dir" rev-parse --show-toplevel 2>/dev/null) || top=""
        # Only an abc-claude checkout counts, never just any repo.
        if [ -n "$top" ] && [ -f "$top/install.sh" ] && [ -f "$top/install.ps1" ] && [ -f "$top/status_line.py" ]; then
            LOCAL_SRC=$(posix_path "$top")
        fi
    fi
    if [ -n "$LOCAL_SRC" ]; then
        FETCH_URL=$LOCAL_SRC
        ORIGIN_URL=$(git -C "$LOCAL_SRC" config --get remote.origin.url 2>/dev/null) || ORIGIN_URL=""
        if [ -z "$ORIGIN_URL" ]; then
            warn "$LOCAL_SRC has no origin remote - using $REPO_URL as origin."
            ORIGIN_URL=$REPO_URL
        fi
        info "Installing from local checkout $LOCAL_SRC (origin $ORIGIN_URL)."
    else
        FETCH_URL=$REPO_URL
        ORIGIN_URL=$REPO_URL
        info "Installing from $REPO_URL."
    fi
}

resolve_target() {
    if [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then
        TARGET=$(posix_path "$CLAUDE_CONFIG_DIR")
        TARGET=${TARGET%/}
        if ! same_path "$TARGET" "$HOME/.claude"; then
            warn "CLAUDE_CONFIG_DIR is $TARGET: the tracked settings.json commands assume ~/.claude."
        fi
    else
        TARGET="$HOME/.claude"
    fi
    info "Target: $TARGET"
}

# in_place - true when the local source checkout is the target itself.
in_place() {
    if [ -z "$LOCAL_SRC" ] || [ ! -e "$TARGET/.git" ]; then return 1; fi
    target_top=$(git -C "$TARGET" rev-parse --show-toplevel 2>/dev/null) || target_top=""
    [ -n "$target_top" ] && same_path "$target_top" "$LOCAL_SRC"
}

# check_source - check a local source clone's master before bootstrap installs
# it; an in-place run installs nothing from it, so it is skipped.
check_source() {
    if [ -z "$LOCAL_SRC" ] || in_place; then return 0; fi
    check_source_master
    warn_source_branch
}

# --- bootstrap --------------------------------------------------------------
# norm_url URL - compare form: slashes, lowercase, no scheme, user, trailing / or .git.
norm_url() {
    printf '%s\n' "$1" | tr '\\' '/' | tr '[:upper:]' '[:lower:]' | sed \
        -e 's#/*$##' -e 's#\.git$##' -e 's#^[a-z+]*://##' -e 's#^[^/@]*@##' -e 's#^\([^/:]*\):#\1/#'
}

same_url() { [ "$(norm_url "$1")" = "$(norm_url "$2")" ]; }

SIGN_IN_HINT="Sign in first (gh auth login, or Git Credential Manager), then re-run."

# check_remote URL die|warn - git ls-remote access check.
check_remote() {
    if git ls-remote "$1" >/dev/null 2>&1; then return 0; fi
    if [ "$2" = die ]; then die "Cannot reach $1. $SIGN_IN_HINT"; fi
    warn "Cannot reach $1. $SIGN_IN_HINT"
    return 1
}

restore_missing() {
    missing=$(git -C "$TARGET" -c core.quotepath=off ls-files -d) || missing=""
    if [ -z "$missing" ]; then return 0; fi
    count=0
    set -f; old_ifs=$IFS; IFS=$NL
    for f in $missing; do
        git -C "$TARGET" checkout -- "$f" || die "Could not restore $f (a running Claude Code session may hold it open). Close Claude Code and re-run."
        count=$((count + 1))
    done
    IFS=$old_ifs; set +f
    info "Restored $count missing tracked file(s)."
}

update_existing() {
    info "$TARGET is an abc-claude checkout - updating it."
    info "Close running Claude Code sessions first: they can hold files open."
    # --force restores missing files with its reset, and must change nothing
    # when the remote is unreachable, so it skips restore_missing.
    if [ "$FORCE" = 1 ]; then
        force_update
        return 0
    fi
    restore_missing
    if [ -n "$(git -C "$TARGET" status --porcelain --untracked-files=no)" ]; then
        warn "Tracked files in $TARGET have local changes - skipping the pull. Commit or discard them, or re-run with --force to back them up and replace them."
        return 0
    fi
    if check_remote "$origin" warn; then
        git -C "$TARGET" pull --ff-only || warn "Could not fast-forward $TARGET; leaving it as-is (re-run with --force to replace it)."
    fi
}

# --- bootstrap: force -------------------------------------------------------
# force_backup FILE - copy FILE (relative to the target) to FILE.bak.<STAMP>.
force_backup() {
    cp -p "$TARGET/$1" "$TARGET/$1.bak.$STAMP" || die "Could not back up $1. $TARGET was not reset."
    BACKUPS="$BACKUPS$1.bak.$STAMP$NL"
}

# backup_local_changes - back up tracked files with staged or unstaged changes,
# and untracked files that origin/master tracks with other content.
backup_local_changes() {
    staged=$(git -C "$TARGET" -c core.quotepath=off diff --cached --name-only) || die "git diff failed in $TARGET. It was not reset."
    unstaged=$(git -C "$TARGET" -c core.quotepath=off diff --name-only) || die "git diff failed in $TARGET. It was not reset."
    tracked=$(git -C "$TARGET" -c core.quotepath=off ls-files) || die "git ls-files failed in $TARGET. It was not reset."
    upstream=$(git -C "$TARGET" -c core.quotepath=off ls-tree -r --name-only refs/remotes/origin/master) \
        || die "git ls-tree of origin/master failed in $TARGET. It was not reset."
    changed=$(printf '%s\n%s\n' "$staged" "$unstaged" | sort -u)
    set -f; old_ifs=$IFS; IFS=$NL
    for f in $changed; do
        if [ -f "$TARGET/$f" ]; then force_backup "$f"; fi
    done
    for f in $upstream; do
        if [ ! -f "$TARGET/$f" ] || printf '%s\n%s\n' "$tracked" "$changed" | grep -Fqx -- "$f"; then continue; fi
        local_id=$(git -C "$TARGET" hash-object -- "$f") || local_id=""
        repo_id=$(git -C "$TARGET" rev-parse -q --verify "refs/remotes/origin/master:$f") || repo_id=""
        if [ "$local_id" != "$repo_id" ]; then force_backup "$f"; fi
    done
    IFS=$old_ifs; set +f
}

# keep_local_commits - put commits that the reset would drop on backup branches:
# master's commits not on origin/master, and a detached HEAD's loose commits.
keep_local_commits() {
    ahead=$(git -C "$TARGET" rev-list --count refs/remotes/origin/master..refs/heads/master 2>/dev/null) || ahead=0
    if [ "${ahead:-0}" -gt 0 ]; then
        git -C "$TARGET" branch -q "backup/$STAMP" refs/heads/master || die "Could not create branch backup/$STAMP. $TARGET was not reset."
        info "Kept $ahead local commit(s) of master on branch backup/$STAMP."
    fi
    if git -C "$TARGET" symbolic-ref -q HEAD >/dev/null 2>&1; then return 0; fi
    loose=$(git -C "$TARGET" rev-list --count HEAD --not --branches --remotes 2>/dev/null) || loose=0
    if [ "${loose:-0}" -gt 0 ]; then
        git -C "$TARGET" branch -q "backup/$STAMP-head" HEAD || die "Could not create branch backup/$STAMP-head. $TARGET was not reset."
        info "Kept $loose commit(s) of the detached HEAD on branch backup/$STAMP-head."
    fi
}

# force_update - back up local changes and commits, then reset master to
# origin/master. Untracked files the repo doesn't track are never touched.
force_update() {
    if ! check_remote "$origin" warn; then
        warn "--force needs the remote: leaving $TARGET as-is."
        return 0
    fi
    if ! git -C "$TARGET" fetch -q origin "+refs/heads/master:refs/remotes/origin/master"; then
        warn "git fetch failed in $TARGET; leaving it as-is."
        return 0
    fi
    backup_local_changes
    keep_local_commits
    if ! git -C "$TARGET" checkout -q -f -B master refs/remotes/origin/master || ! git -C "$TARGET" reset -q --hard refs/remotes/origin/master; then
        die "git checkout failed partway (a running Claude Code session may hold a file open). Close Claude Code and re-run with --force."
    fi
    git -C "$TARGET" branch -q -u origin/master master || warn "git branch -u origin/master failed in $TARGET."
    info "Reset $TARGET to origin/master."
}

warn_uncommitted_source() {
    if [ -n "$LOCAL_SRC" ] && [ -n "$(git -C "$LOCAL_SRC" status --porcelain)" ]; then
        warn "$LOCAL_SRC has uncommitted edits: they are not carried over. Commit them, then re-run."
    fi
}

clone_fresh() {
    check_remote "$FETCH_URL" die
    info "Cloning into $TARGET."
    git clone -q -c core.autocrlf=false --branch master "$FETCH_URL" "$TARGET" || die "git clone of $FETCH_URL failed."
    if [ "$FETCH_URL" != "$ORIGIN_URL" ]; then
        git -C "$TARGET" remote set-url origin "$ORIGIN_URL" || die "git remote set-url failed."
    fi
}

# unfinished_adopt - true when the target's .git has an unborn HEAD and no
# local branches: an adopt stopped before its reset, with no history to lose.
unfinished_adopt() {
    if git -C "$TARGET" rev-parse --verify -q HEAD >/dev/null 2>&1; then return 1; fi
    [ -z "$(git -C "$TARGET" for-each-ref refs/heads)" ]
}

restart_adopt() {
    warn "Found an unfinished adopt in $TARGET: starting it again."
    rm -rf "$TARGET/.git"
    adopt_existing
}

bootstrap() {
    if in_place; then
        info "Running from the checkout at $TARGET - using it in place."
        if [ "$FORCE" = 1 ]; then info "--force doesn't apply to an in-place run: leaving $TARGET as-is."; fi
        return 0
    fi
    if [ -e "$TARGET/.git" ]; then
        origin=$(git -C "$TARGET" config --get remote.origin.url 2>/dev/null) || origin=""
        if [ -n "$origin" ] && same_url "$origin" "$ORIGIN_URL"; then
            if unfinished_adopt; then
                restart_adopt
                return 0
            fi
            update_existing
            return 0
        fi
        # An adopt from a clone elsewhere stopped before remote set-url: origin
        # is still that clone's path.
        if [ -n "$LOCAL_SRC" ] && [ -n "$origin" ] && same_path "$origin" "$LOCAL_SRC" && unfinished_adopt; then
            restart_adopt
            return 0
        fi
        die "$TARGET is a git repo with a different origin (${origin:-none}). Move it aside or set CLAUDE_CONFIG_DIR, then re-run. Nothing was changed."
    fi
    if [ -e "$TARGET" ] && [ ! -d "$TARGET" ]; then
        die "$TARGET exists and is not a directory. Move it aside, then re-run."
    fi
    warn_uncommitted_source
    if [ -d "$TARGET" ]; then
        adopt_existing
    else
        clone_fresh
    fi
}

# --- bootstrap: adopt -------------------------------------------------------
# abort_adopt MESSAGE - undo the git init of a failed adopt, then exit 1.
abort_adopt() {
    rm -rf "$TARGET/.git"
    die "$1 Nothing was changed."
}

# backup_conflicts - copy files that differ from the repo (content, not line
# endings) to <path>.bak.<STAMP>.
backup_conflicts() {
    conflicts=$(git -C "$TARGET" -c core.quotepath=off diff --name-only --diff-filter=MT 2>/dev/null) \
        || abort_adopt "git diff failed in $TARGET."
    if [ -z "$conflicts" ]; then return 0; fi
    set -f; old_ifs=$IFS; IFS=$NL
    for f in $conflicts; do
        cp -p "$TARGET/$f" "$TARGET/$f.bak.$STAMP" || abort_adopt "Could not back up $f."
        BACKUPS="$BACKUPS$f.bak.$STAMP$NL"
    done
    IFS=$old_ifs; set +f
}

# normalize_eol - rewrite tracked files whose working copy still has CRLF.
normalize_eol() {
    crlf=$(git -C "$TARGET" -c core.quotepath=off ls-files --eol | awk -F "$TAB" '$1 ~ /w\/(crlf|mixed)/ { print $2 }') || crlf=""
    if [ -z "$crlf" ]; then return 0; fi
    count=0
    set -f; old_ifs=$IFS; IFS=$NL
    for f in $crlf; do
        rm -f "$TARGET/$f"
        git -C "$TARGET" checkout -- "$f" || die "Could not rewrite $f (a running Claude Code session may hold it open). Close Claude Code and re-run."
        count=$((count + 1))
    done
    IFS=$old_ifs; set +f
    info "Rewrote $count tracked file(s) with LF line endings."
}

adopt_existing() {
    check_remote "$FETCH_URL" die
    warn "Adopting the existing $TARGET: close running Claude Code sessions first, since they can hold files open."
    git -C "$TARGET" init -q -b master || abort_adopt "git init failed in $TARGET."
    git -C "$TARGET" config core.autocrlf false || abort_adopt "git config failed in $TARGET."
    git -C "$TARGET" remote add origin "$FETCH_URL" || abort_adopt "git remote add failed."
    git -C "$TARGET" fetch -q origin || abort_adopt "git fetch from $FETCH_URL failed."
    # A missing origin/master is left to the reset below, which reports it.
    if gitignore=$(git -C "$TARGET" ls-tree --name-only origin/master -- .gitignore 2>/dev/null) && [ -z "$gitignore" ]; then
        abort_adopt "The fetched master has no .gitignore."
    fi
    git -C "$TARGET" reset -q origin/master || abort_adopt "git reset to origin/master failed."
    git -C "$TARGET" branch -q -u origin/master || abort_adopt "git branch -u origin/master failed."
    if [ "$FETCH_URL" != "$ORIGIN_URL" ]; then
        git -C "$TARGET" remote set-url origin "$ORIGIN_URL" || abort_adopt "git remote set-url failed."
    fi
    backup_conflicts
    git -C "$TARGET" checkout -- . || die "git checkout failed partway (a running Claude Code session may hold a file open). Close Claude Code and re-run: the re-run restores the missing files."
    normalize_eol
    info "Adopted $TARGET."
}

# --- machine-local ----------------------------------------------------------
NO_ADMIN_LINE="No admin rights or Developer Mode here: don't suggest elevated installs, symlinks or HKLM edits."

setup_local_md() {
    local_md="$TARGET/rules/local.md"
    template="$TARGET/templates/local.md"
    if [ -e "$local_md" ]; then
        info "rules/local.md exists - leaving it unchanged."
        return 0
    fi
    if [ ! -f "$template" ]; then
        warn "templates/local.md is missing - skipping rules/local.md."
        return 0
    fi
    host=$(hostname 2>/dev/null | tr -d '\r') || host=""
    if [ -z "$host" ]; then host=$(uname -n); fi
    label=$(ask "Machine label" "$host")
    admin=$(ask "Admin rights or Developer Mode available? (y/n)" "y")
    admin_line=""
    case "$admin" in
        [Nn]*) admin_line=$NO_ADMIN_LINE ;;
    esac
    mkdir -p "$TARGET/rules"
    awk -v m="This machine: $label." -v a="$admin_line" '
        $0 == "{{MACHINE_LINE}}" { print m; next }
        $0 == "{{ADMIN_LINE}}" { if (a != "") print a; next }
        { print }' "$template" > "$local_md"
    info "Created rules/local.md."
}

setup_identity() {
    name=$(git -C "$TARGET" config --local --get user.name 2>/dev/null) || name=""
    email=$(git -C "$TARGET" config --local --get user.email 2>/dev/null) || email=""
    if [ -n "$name" ] && [ -n "$email" ]; then
        info "Git identity for this repo: $name <$email>."
        return 0
    fi
    if [ -z "$name" ]; then
        global_name=$(git config --global --get user.name 2>/dev/null) || global_name=""
        name=$(ask "Git user.name for this repo" "$global_name")
    fi
    if [ -z "$email" ]; then
        global_email=$(git config --global --get user.email 2>/dev/null) || global_email=""
        email=$(ask "Git user.email for this repo" "$global_email")
    fi
    if [ -n "$name" ]; then git -C "$TARGET" config user.name "$name"; fi
    if [ -n "$email" ]; then git -C "$TARGET" config user.email "$email"; fi
    if [ -n "$name" ] && [ -n "$email" ]; then
        info "Git identity for this repo: $name <$email>."
    else
        warn "Git identity for this repo is not set: run git -C \"$TARGET\" config user.name \"Your Name\" and git -C \"$TARGET\" config user.email you@example.com."
    fi
}

# --- checks -----------------------------------------------------------------
MANAGED_KEYS_PY='
import json, sys
KEYS = ("allowManagedHooksOnly", "allowManagedPermissionRulesOnly", "disableAllHooks", "hooks",
        "statusLine", "enabledPlugins", "extraKnownMarketplaces", "strictKnownMarketplaces",
        "blockedMarketplaces")
try:
    with open(sys.argv[1], encoding="utf-8-sig") as f:
        data = json.load(f)
except Exception:
    sys.stdout.buffer.write(b"!unreadable\n")
    sys.exit(0)
found = [k for k in KEYS if isinstance(data, dict) and k in data]
sys.stdout.buffer.write((", ".join(found) + "\n").encode("utf-8"))
'

managed_paths() {
    if [ -n "${ABC_CLAUDE_MANAGED_PATHS:-}" ]; then
        printf '%s\n' "$ABC_CLAUDE_MANAGED_PATHS" | tr ';' '\n'
    elif [ "$IS_WINDOWS" = 1 ]; then
        printf '%s\n' 'C:\Program Files\ClaudeCode\managed-settings.json'
    elif [ "$(uname -s)" = Darwin ]; then
        printf '%s\n' '/Library/Application Support/ClaudeCode/managed-settings.json'
    else
        printf '%s\n' '/etc/claude-code/managed-settings.json'
    fi
}

report_managed() {
    paths=$(managed_paths)
    found=0
    set -f; old_ifs=$IFS; IFS=$NL
    for managed in $paths; do
        if [ -z "$managed" ]; then continue; fi
        managed_file=$(posix_path "$managed")
        if [ ! -f "$managed_file" ]; then continue; fi
        found=1
        warn "Managed settings found: $managed"
        keys=$("$PY" -c "$MANAGED_KEYS_PY" "$managed_file") || keys="!unreadable"
        if [ "$keys" = "!unreadable" ]; then
            warn "Could not parse $managed as JSON."
        elif [ -n "$keys" ]; then
            warn "Managed keys that affect this config: $keys"
        else
            info "No managed keys that affect this config."
        fi
    done
    IFS=$old_ifs; set +f
    if [ "$found" = 0 ]; then info "No managed settings found."; fi
}

check_python() {
    if have python && python --version >/dev/null 2>&1; then
        info "python resolves: $(python --version 2>&1 | tr -d '\r')."
    elif have python3; then
        warn "Only python3 is on PATH, but the hooks and the statusline run 'python'. Fix: install python-is-python3 (Debian/Ubuntu) or put a 'python' link to python3 on PATH."
    else
        warn "python is not on PATH: the hooks and the statusline need it."
    fi
}

# --- plugin sync ------------------------------------------------------------
# manifest: "P<TAB>id" per enabledPlugins key, "M<TAB>name<TAB>source" per
# extraKnownMarketplaces entry. enabled: the ids set to true, one per line.
# ids/names: one per line from CLI JSON on stdin, without Claude Code's own
# @builtin plugins.
PLUGINS_PY='
import json, sys
mode = sys.argv[1]
if mode == "manifest":
    with open(sys.argv[2], encoding="utf-8-sig") as f:
        settings = json.load(f)
    lines = ["P\t" + pid for pid in (settings.get("enabledPlugins") or {})]
    for name, entry in (settings.get("extraKnownMarketplaces") or {}).items():
        src = (entry or {}).get("source") or {}
        arg = {"github": src.get("repo"), "git": src.get("url"), "url": src.get("url"),
               "directory": src.get("path"), "file": src.get("path")}.get(src.get("source")) or ""
        lines.append("M\t" + name + "\t" + arg)
elif mode == "enabled":
    with open(sys.argv[2], encoding="utf-8-sig") as f:
        lines = [pid for pid, on in (json.load(f).get("enabledPlugins") or {}).items() if on]
else:
    key = "id" if mode == "ids" else "name"
    lines = [str(item[key]) for item in json.load(sys.stdin.buffer) if isinstance(item, dict) and item.get(key)]
    lines = [line for line in lines if not line.endswith("@builtin")]
sys.stdout.buffer.write("".join(line + "\n" for line in lines).encode("utf-8"))
'

plugin_sync() {
    if ! have claude; then
        warn "claude is not on PATH - skipping plugin sync."
        return 0
    fi
    settings="$TARGET/settings.json"
    if [ ! -f "$settings" ]; then
        warn "settings.json is missing - skipping plugin sync."
        return 0
    fi
    manifest=$("$PY" -c "$PLUGINS_PY" manifest "$settings") || {
        warn "Could not read the plugin manifest from settings.json - skipping plugin sync."
        return 0
    }
    installed=$(claude plugin list --json </dev/null | "$PY" -c "$PLUGINS_PY" ids) || {
        warn "Could not list installed plugins (claude plugin list --json) - skipping plugin sync."
        return 0
    }
    known=$(claude plugin marketplace list --json </dev/null | "$PY" -c "$PLUGINS_PY" names) || {
        warn "Could not list marketplaces (claude plugin marketplace list --json) - skipping plugin sync."
        return 0
    }
    snapshot=$(mktemp)
    cp "$settings" "$snapshot"
    present=""
    added=""
    failed=""
    set -f; old_ifs=$IFS; IFS=$NL
    for line in $manifest; do
        kind=${line%%"$TAB"*}
        if [ "$kind" != M ]; then continue; fi
        rest=${line#*"$TAB"}
        name=${rest%%"$TAB"*}
        source=${rest#*"$TAB"}
        if printf '%s\n' "$known" | grep -Fqx -- "$name" || [ "$name" = claude-plugins-official ]; then
            present="$present, marketplace $name"
        elif [ -z "$source" ]; then
            warn "Marketplace $name has a source type the installer can't add: add it with claude plugin marketplace add."
            failed="$failed, marketplace $name"
        elif claude plugin marketplace add "$source" </dev/null; then
            added="$added, marketplace $name"
        else
            warn "Could not add marketplace $name ($source)."
            failed="$failed, marketplace $name"
        fi
    done
    for line in $manifest; do
        kind=${line%%"$TAB"*}
        if [ "$kind" != P ]; then continue; fi
        pid=${line#*"$TAB"}
        if printf '%s\n' "$installed" | grep -Fqx -- "$pid"; then
            present="$present, $pid"
        elif claude plugin install "$pid" </dev/null; then
            added="$added, $pid"
        else
            warn "Could not install $pid."
            failed="$failed, $pid"
        fi
    done
    extras=""
    for pid in $installed; do
        if ! printf '%s\n' "$manifest" | grep -Fqx -- "P$TAB$pid"; then extras="$extras$pid$NL"; fi
    done
    IFS=$old_ifs; set +f
    if [ -n "$present" ]; then info "Already present: ${present#, }"; fi
    if [ -n "$added" ]; then info "Installed: ${added#, }"; fi
    if [ -n "$failed" ]; then warn "Failed: ${failed#, }"; fi
    if [ -n "$extras" ]; then
        set -f; IFS=$NL
        for pid in $extras; do
            if [ "$PRUNE" = 1 ] && [ "$YES" = 0 ]; then
                answer=$(ask "Uninstall $pid (installed but not in settings.json)? (y/n)" "n")
                case "$answer" in
                    [Yy]*)
                        if claude plugin uninstall "$pid" </dev/null; then info "Uninstalled $pid."; else warn "Could not uninstall $pid."; fi ;;
                    *) info "Kept $pid." ;;
                esac
            else
                info "Installed but not in settings.json: $pid"
            fi
        done
        IFS=$old_ifs; set +f
        if [ "$PRUNE" = 1 ] && [ "$YES" = 1 ]; then
            info "Non-interactive run: prune only reports."
        elif [ "$PRUNE" = 0 ]; then
            info "Re-run with --prune (-Prune) to choose which of these to uninstall."
        fi
    fi
    # After prune too: claude plugin uninstall may rewrite settings.json as well.
    # git, not cmp, which a minimal Fedora lacks; --no-filters hashes the bytes as they are.
    hashes=$(git -C "$TARGET" hash-object --no-filters -- "$snapshot" "$settings")
    if [ "${hashes%%"$NL"*}" != "${hashes#*"$NL"}" ]; then
        cp "$snapshot" "$settings"
        info "Restored settings.json after the claude CLI changed it: the tracked file is the plugin manifest."
    fi
    rm -f "$snapshot"
}

# --- plugin tools -----------------------------------------------------------
plugin_enabled() { printf '%s\n' "$enabled" | grep -Fqx -- "$1"; }

# need_tool CMD PLUGINS HINT NAME COMMAND... - when an enabled plugin of PLUGINS needs CMD and it is
# missing, offer to install NAME with COMMAND; one warning, with HINT, when CMD stays missing.
need_tool() {
    if have "$1"; then return 0; fi
    needed_by=""
    for plugin in $2; do
        if plugin_enabled "$plugin@claude-plugins-official"; then needed_by=$plugin; break; fi
    done
    if [ -z "$needed_by" ]; then return 0; fi
    need_cmd=$1; need_name=$4
    why="'$need_cmd' is not on PATH: the $needed_by plugin needs it. Install it with: $3"
    shift 4
    # npm or dotnet is missing when its own offer was declined or failed.
    if have "$1"; then offer "$need_name" "$need_cmd" "$why" "$@"; else warn "$why"; fi
}

# install_node_tarball - Node.js 24 LTS from nodejs.org into ~/.local, checked against its
# SHASUMS256.txt before anything is unpacked.
install_node_tarball() {
    case "$(uname -m)" in
        x86_64) arch=x64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) err "nodejs.org has no Linux build for $(uname -m)."; return 1 ;;
    esac
    base=https://nodejs.org/dist/latest-v24.x
    sum=$(curl -fsSL "$base/SHASUMS256.txt" | grep -- "-linux-$arch\.tar\.gz\$") || return 1
    archive=${sum##* }
    top=${archive%.tar.gz}
    work=$(mktemp -d)
    info "Downloading $archive."
    if curl -fsSL "$base/$archive" -o "$work/$archive" \
        && (cd "$work" && printf '%s\n' "$sum" | sha256sum -c --quiet -) \
        && mkdir -p "$HOME/.local" \
        && tar -xzf "$work/$archive" -C "$HOME/.local" --strip-components=1 --no-same-owner \
            "$top/bin" "$top/include" "$top/lib" "$top/share"; then
        status=0
    else
        status=1
    fi
    rm -rf "$work"
    return "$status"
}

# install_node - apt's Node.js is too old for the plugins, so apt systems get the tarball.
install_node() {
    if [ "$IS_WINDOWS" = 1 ]; then winget_install OpenJS.NodeJS.LTS; return; fi
    if have apt-get; then install_node_tarball; return; fi
    if have brew; then brew install node; return; fi
    install_pkg nodejs npm
}

# install_yt_dlp - from brew, else from PyPI: sites break old releases, and
# distribution packages lag behind.
install_yt_dlp() {
    if have brew; then brew install yt-dlp; return; fi
    have pipx || install_pkg pipx python-pipx || return 1
    pipx install "yt-dlp[default,curl-cffi]"
}

# install_deno - brew and pacman package it; elsewhere deno.land's installer runs, with
# CI set so it opens no prompts of its own on /dev/tty.
install_deno() {
    if [ "$IS_WINDOWS" = 1 ]; then winget_install DenoLand.Deno --scope user; return; fi
    if have brew; then brew install deno; return; fi
    if have pacman; then install_pkg deno; return; fi
    have unzip || install_pkg unzip || return 1
    run_script https://deno.land/install.sh env CI=1 sh -s -- --no-modify-path
}

# media_tool NAME WINGET_ID UNIX_COMMAND... - install a media tool; a failure
# is only a warning.
media_tool() {
    tool=$1; winget_id=$2; shift 2
    info "'$tool' is not installed - attempting to install it..."
    if [ "$IS_WINDOWS" = 1 ]; then set -- winget_install "$winget_id" --scope user; fi
    if "$@" </dev/null; then info "Installed '$tool'."; note_user_dir "$tool"; else warn "Could not install '$tool': the watch plugin needs it."; fi
}

plugin_tools() {
    enabled=$("$PY" -c "$PLUGINS_PY" enabled "$TARGET/settings.json") || {
        warn "Could not read settings.json - skipping the plugin tools check."
        return 0
    }
    if [ "$IS_WINDOWS" = 0 ] && have apt-get; then
        node_hint="re-run this installer: it unpacks the Node.js 24 LTS tarball from https://nodejs.org/dist/latest-v24.x/ into ~/.local"
    else
        node_hint=$(install_hint OpenJS.NodeJS.LTS nodejs npm)
    fi
    need_tool npx "chrome-devtools-mcp pyright-lsp" "$node_hint" Node.js install_node
    # A distribution's npm installs globals under the root-owned /usr.
    if [ "$(uname -s)" = Linux ]; then set -- --prefix "$HOME/.local"; else set --; fi
    need_tool pyright-langserver pyright-lsp "npm install -g pyright${1:+ $*}" pyright npm install -g pyright "$@"
    need_tool dotnet csharp-lsp "$(install_hint Microsoft.DotNet.SDK.10 dotnet-sdk-10.0 dotnet-sdk)" ".NET 10 SDK" \
        system_install Microsoft.DotNet.SDK.10 dotnet-sdk-10.0 dotnet-sdk
    need_tool csharp-ls csharp-lsp "dotnet tool install --global csharp-ls --version 0.28.0" \
        csharp-ls dotnet tool install --global csharp-ls --version 0.28.0
    if plugin_enabled "watch@claude-video"; then
        # ffprobe comes in the ffmpeg package, and the plugin needs both.
        if ! have ffmpeg || ! have ffprobe; then media_tool ffmpeg Gyan.FFmpeg install_pkg ffmpeg; fi
        have yt-dlp || media_tool yt-dlp yt-dlp.yt-dlp install_yt_dlp
        offer deno deno "" install_deno
    fi
}

# --- summary ----------------------------------------------------------------
summary() {
    if [ -n "$BACKUPS" ]; then
        info "Backed up files that differed from the repo (compare them, then delete the backups):"
        printf '%s' "$BACKUPS" | sed 's/^/    /'
    fi
    if [ -d "$TARGET/.git" ]; then
        local_only=$(git -C "$TARGET" -c core.quotepath=off ls-files -o --exclude-standard) || local_only=""
        if [ -n "$local_only" ]; then
            info "Local-only files to review (commit them or delete them):"
            printf '%s\n' "$local_only" | sed 's/^/    /'
        fi
    fi
    set -f; old_ifs=$IFS; IFS=:
    for dir in $NEW_PATH_DIRS; do
        rel=${dir#"$HOME"/}
        info "~/$rel was not on PATH when this run started. If a new terminal doesn't find what was installed there, add this line to ~/.bashrc (abc-bash's .bashrc already has it): export PATH=\"\$HOME/$rel:\$PATH\""
    done
    IFS=$old_ifs; set +f
    if [ "$WARNINGS" -gt 0 ]; then info "Done with $WARNINGS warning(s)."; else info "Done."; fi
}

# --- main -------------------------------------------------------------------
# winget and npm put programs on the registry PATH only, which this window may predate.
if [ "$IS_WINDOWS" = 1 ]; then refresh_path; fi
install_deps
find_source
resolve_target
check_source
bootstrap
setup_local_md
setup_identity
report_managed
check_python
offer_claude
plugin_sync
plugin_tools
summary
