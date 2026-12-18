"""Harness for the installer scenario tests (test_installer.py).

Each Sandbox is a temp directory holding everything one scenario needs, so no
test touches the network, a real package manager, the real ~/.claude or the
user's git config:

    root/seed/          working repo the fixture remote is built from (branch master)
    root/remote.git     bare repo used as ABC_CLAUDE_REPO
    root/home/          HOME and USERPROFILE; root/home/.claude is CLAUDE_CONFIG_DIR
    root/downloads/     install.sh and install.ps1 copied out of any git repo
                        (the "download and inspect" route)
    root/bin/           first on PATH; holds the fakes a test adds (claude, winget, apt-get, ...)
    root/present/NAME/  one directory per program the installers offer, each already installed
                        (so the default scenario offers nothing); env_without hides one
    root/shield/        curl that serves only what a test serves (404 otherwise), and failing wget, winget
    root/pf, appdata, localappdata   %ProgramFiles%, %APPDATA%, %LOCALAPPDATA% on Windows
    root/gitconfig      GIT_CONFIG_GLOBAL, with a test identity

The PATH of a run is built from scratch: those directories, then Python and
Git's own, never the real PATH. On Linux the system directories are shadowed
copies of the real ones without the package managers, downloaders and offered
programs (BLOCKED). In install.ps1 the registry PATH reads and the downloads
(Invoke-RestMethod, Invoke-WebRequest) are redirected into the sandbox by
prepare_ps1; a copy is made, the repo's file is untouched.

Interpreters: "sh" is Git Bash's bash.exe on Windows and `sh` elsewhere;
"powershell" (Windows PowerShell 5.1) and "pwsh" run install.ps1 on Windows only.
Sandbox.linux() makes the sh runs look like Linux (fake uname, id) even on Git Bash.
"""

import atexit
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import fake_tool as ft

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
IS_WINDOWS = os.name == "nt"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
INTERPRETERS = ("sh", "powershell", "pwsh")
FIXTURE_IDENT = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com")

FIXTURE_SETTINGS = {
    "model": "opus",
    "enabledPlugins": {
        "alpha@claude-plugins-official": True,
        "beta@extra-market": False,
    },
    "extraKnownMarketplaces": {
        "extra-market": {"source": {"source": "github", "repo": "example/extra-market"}},
    },
}

# Files committed to the fixture remote, besides the real ones in COPIED_FILES.
FIXTURE_FILES = {
    "CLAUDE.md": "# Fixture global rules\n",
    "status_line.py": "print('fixture statusline')\n",
    "rules/dev-tooling.md": "# Fixture tooling rules\n",
    "skills/handoff/SKILL.md": "# Fixture skill\n",
    "settings.json": json.dumps(FIXTURE_SETTINGS, indent=2) + "\n",
}
# Real files from this checkout, so the fixture exercises the real ignore rules,
# template and installers.
COPIED_FILES = (".gitignore", ".gitattributes", "install.sh", "install.ps1", "templates/local.md")

# Programs the installers offer, each present by default. A package manager or
# language tool such as npm and dotnet is present but fails its installs, so a
# test that wants installs puts a working fake in bin/.
PRESENT = {"gh": 0, "node": 0, "npm": 1, "npx": 0, "pyright": 0, "pyright-langserver": 0, "dotnet": 1,
           "csharp-ls": 0, "deno": 0, "ffmpeg": 0, "ffprobe": 0, "yt-dlp": 0}

# Names removed from the shadowed system directories on Linux: package managers,
# downloaders, anything the installers offer, and anything that talks to the network.
BLOCKED = frozenset("""apt apt-get dnf yum pacman zypper apk brew port snap sudo doas curl wget winget choco scoop
    pipx pip gh node nodejs npm npx corepack pyright pyright-langserver dotnet csharp-ls deno claude ffmpeg ffprobe
    yt-dlp powershell pwsh""".split())

PS_CACHE = os.path.join(tempfile.gettempdir(), "abc-claude-test-psmodulecache")

# Added to the copy of install.ps1 after its param block. Registry PATH reads and
# writes go to FAKE_USER_PATH, and irm / iwr answer from the fake web.
PS_SHIM = r'''
# --- test shim ---
$global:FakeEnv = New-Object psobject
$global:FakeEnv | Add-Member -MemberType ScriptMethod -Name GetEnvironmentVariable -Value {
    param($Name, $Scope)
    if ($Name -eq 'Path' -and $Scope -eq 'Machine') { return '' }
    if ($Name -eq 'Path' -and $Scope -eq 'User') {
        if (Test-Path -LiteralPath $env:FAKE_USER_PATH) { return (Get-Content -Raw -LiteralPath $env:FAKE_USER_PATH).Trim() }
        return ''
    }
    if ($Scope -and $Scope -ne 'Process') { return $null }
    return [System.Environment]::GetEnvironmentVariable($Name)
}
$global:FakeEnv | Add-Member -MemberType ScriptMethod -Name SetEnvironmentVariable -Value {
    param($Name, $Value, $Scope)
    if ($Name -eq 'Path' -and $Scope -eq 'User') { Set-Content -LiteralPath $env:FAKE_USER_PATH -Value $Value -Encoding ASCII; return }
    if ($Scope -and $Scope -ne 'Process') { return }
    [System.Environment]::SetEnvironmentVariable($Name, $Value)
}
function global:Invoke-RestMethod {
    param([Parameter(Position = 0)][string]$Uri, [string]$OutFile, [Parameter(ValueFromRemainingArguments = $true)]$Rest)
    $target = if ($OutFile) { $OutFile } else { '-' }
    $lines = @(& $env:FAKE_PYTHON $env:FAKE_WEB_PY '--ps' $Uri $target)
    if ($LASTEXITCODE -ne 0) { throw "The remote server returned an error: $Uri" }
    if (-not $OutFile) { return ($lines -join "`n") }
}
function global:Invoke-WebRequest {
    param([Parameter(Position = 0)][string]$Uri, [string]$OutFile, [Parameter(ValueFromRemainingArguments = $true)]$Rest)
    $target = if ($OutFile) { $OutFile } else { '-' }
    $lines = @(& $env:FAKE_PYTHON $env:FAKE_WEB_PY '--ps' $Uri $target)
    if ($LASTEXITCODE -ne 0) { throw "The remote server returned an error: $Uri" }
    if (-not $OutFile) { return [pscustomobject]@{ StatusCode = 200; Content = ($lines -join "`n") } }
}
# --- end test shim ---
'''


def prepare_ps1(text):
    """install.ps1 for a sandbox run: [Environment] PATH calls and downloads go to the fakes."""
    text = re.sub(r"\[(?:System\.)?Environment\]::((?:Get|Set)EnvironmentVariable)\(", r"$global:FakeEnv.\1(", text,
                  flags=re.IGNORECASE)
    match = re.search(r"^param\(", text, re.MULTILINE)
    if not match:
        raise AssertionError("install.ps1 has no param block to insert the test shim after")
    depth = 0
    for i in range(match.end() - 1, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            break
    end = text.index("\n", i) + 1
    return text[:end] + PS_SHIM.lstrip("\n") + text[end:]


def git(*args, cwd=None, check=True):
    """Run git, return stdout (UTF-8)."""
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise AssertionError("git %s failed (%d): %s" % (" ".join(args), proc.returncode, proc.stderr))
    return proc.stdout


def git_root():
    """Git for Windows' install root, found from `git --exec-path`, or None."""
    try:
        exec_path = subprocess.run(["git", "--exec-path"], capture_output=True, encoding="utf-8",
                                   check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return Path(exec_path).parents[2]  # <root>/mingw64/libexec/git-core


def git_bash():
    """Git for Windows' usr/bin/bash.exe, or None. Not bin/bash.exe: that wrapper puts /usr/bin
    ahead of PATH, so no fake could shadow a real tool."""
    root = git_root()
    bash = root / "usr" / "bin" / "bash.exe" if root else None
    return str(bash) if bash and bash.is_file() else None


def interpreter_command(name):
    """argv prefix that runs an installer under `name`, or None when unavailable."""
    if name == "sh":
        if IS_WINDOWS:
            bash = git_bash()
            return [bash] if bash else None
        sh = shutil.which("sh")
        return [sh] if sh else None
    if not IS_WINDOWS:
        return None  # install.ps1 is the Windows installer
    exe = shutil.which("powershell" if name == "powershell" else "pwsh")
    return [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"] if exe else None


def translate_flag(arg, interp):
    """--yes -> -Yes for install.ps1; other arguments pass through."""
    if interp != "sh" and arg.startswith("--"):
        return "-" + arg[2:].capitalize()
    return arg


_system_dirs = None


def system_dirs():
    """Directories holding Python, Git and the system's own tools; never a real package manager or downloader."""
    global _system_dirs
    if _system_dirs is not None:
        return _system_dirs
    py = os.path.dirname(sys.executable)
    if IS_WINDOWS:
        root = git_root()
        _system_dirs = [py] + ([str(root / "mingw64" / "bin"), str(root / "usr" / "bin"), str(root / "cmd")] if root else [])
        return _system_dirs
    base = tempfile.mkdtemp(prefix="abc-claude-sys-")
    atexit.register(shutil.rmtree, base, True)
    real = [py] + [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    _system_dirs = []
    for i, directory in enumerate(dict.fromkeys(real)):
        if not os.path.isdir(directory):
            continue
        shadow = os.path.join(base, str(i))
        os.mkdir(shadow)
        for entry in os.listdir(directory):
            if entry not in BLOCKED:
                os.symlink(os.path.join(directory, entry), os.path.join(shadow, entry))
        _system_dirs.append(shadow)
    return _system_dirs


def make_writable_and_remove(path):
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            file = os.path.join(dirpath, name)
            if os.path.islink(file):
                continue   # chmod follows links: a shadow dir's would strip the real Python's execute bit
            try:
                os.chmod(file, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout or ""
        self.stderr = proc.stderr or ""
        self.output = ANSI.sub("", self.stdout + self.stderr)

    def __repr__(self):
        return "exit %d\n%s" % (self.returncode, self.output)


def node_tarball(version, arch):
    """A .tar.gz laid out like nodejs.org's, with fake programs in bin/."""
    top = "node-v%s-linux-%s" % (version, arch)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, data, mode=0o644):
            info = tarfile.TarInfo(top + "/" + name)
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))
        for tool in ("node", "npm", "npx"):
            body = '#!/bin/sh\nexec "%s" "%s" %s 0 "$@"\n' % (ft.PY, ft.THIS, tool)
            add("bin/" + tool, body.encode("utf-8"), 0o755)
        add("CHANGELOG.md", b"# Node.js changelog\n")
        add("LICENSE", b"MIT\n")
        add("README.md", b"# Node.js\n")
        add("include/node/node.h", b"/* fake */\n")
        add("lib/node_modules/npm/package.json", b'{"name": "npm"}\n')
        add("share/doc/node/gdbinit", b"# fake\n")
    return buf.getvalue()


class Sandbox:
    def __init__(self, spaced=False):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="abc-claude test-" if spaced else "abc-claude-test-")))
        self.seed = self.root / "seed"
        self.remote = self.root / "remote.git"
        self.home = self.root / "home"
        self.target = self.home / ".claude"
        self.downloads = self.root / "downloads"
        self.bin = self.root / "bin"
        self.shield = self.root / "shield"
        self.shield_exe = self.root / "shield-exe"
        self.pf = self.root / "pf"
        self.appdata = self.root / "appdata"
        self.localappdata = self.root / "localappdata"
        self.gitconfig = self.root / "gitconfig"
        self.no_managed = self.root / "no-managed-settings.json"
        self.claude_log = self.root / "claude-calls.log"
        self.claude_state = self.root / "claude-state.json"
        self.tool_log = self.root / "tool-calls.log"
        self.stdin_log = self.root / "stdin-reads.log"
        self.web_log = self.root / "web-requests.log"
        self.web_state = self.root / "web-state.json"
        self.ps_log = self.root / "powershell-calls.log"
        self.path_log = self.root / "claude-paths.log"
        self.user_path = self.root / "user-path.txt"
        self.flavour = "native"
        self.uid = 1000
        self.mask_count = 0
        for d in (self.home, self.downloads, self.bin, self.shield, self.pf, self.appdata / "npm", self.localappdata):
            d.mkdir(parents=True)
        self.set_global_identity("Test User", "test@example.com")
        for name, code in PRESENT.items():
            ft.write_stub_pair(self.root / "present" / name, name, code)
        ft.write_script_stub(self.shield, "curl", "fake_web.py", "curl")
        ft.write_stub_pair(self.shield, "wget", 1)
        if IS_WINDOWS:
            ft.write_stub_pair(self.shield, "winget", 1)
            self.shield_exe.mkdir()
            for name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
                stub = self.shield_exe / name
                stub.write_bytes(('#!/bin/sh\nexec "%s" "%s" powershell 0 "$@"\n' % (ft.PY, ft.THIS)).encode("utf-8"))
                stub.chmod(0o755)
        for name in ("install.sh", "install.ps1"):
            if (REPO_ROOT / name).is_file():
                (self.downloads / name).write_bytes(self.copied(name))

    @staticmethod
    def copied(rel):
        src = REPO_ROOT / rel
        if not src.is_file():
            return b"# not in this checkout yet\n"
        data = src.read_bytes()
        return prepare_ps1(data.decode("utf-8")).encode("utf-8") if rel == "install.ps1" else data

    def cleanup(self):
        make_writable_and_remove(self.root)

    def linux(self, uid=1000):
        """Make sh runs look like Linux: fake uname and id first on PATH, POSIX-style paths."""
        self.flavour = "linux"
        self.uid = uid
        uname = ('#!/bin/sh\ncase "$*" in\n  -m) echo x86_64;;\n  -n) echo fakehost;;\n  -r) echo 6.8.0;;\n  -o) echo GNU/Linux;;\n'
                 '  -s|"") echo Linux;;\n  *) echo "Linux fakehost 6.8.0 #1 SMP x86_64 GNU/Linux";;\nesac\n')
        ident = ('#!/bin/sh\ncase "$1" in\n  -u) echo "$FAKE_UID";;\n  -un) echo tester;;\n  -g) echo 1000;;\n'
                 '  *) echo "uid=$FAKE_UID(tester) gid=1000(tester) groups=1000(tester)";;\nesac\n')
        for name, text in (("uname", uname), ("id", ident)):
            (self.bin / name).write_bytes(text.encode("utf-8"))
            (self.bin / name).chmod(0o755)
        ft.write_stub(self.bin, "python3", 'exec "%s" "$@"' % ft.PY, '"%s" %%*' % sys.executable)

    # --- fixture remote -----------------------------------------------------
    def make_remote(self, files=None):
        """Build seed (master) from FIXTURE_FILES + COPIED_FILES + `files`, then bare-clone it to remote.git."""
        content = dict(FIXTURE_FILES)
        for rel in COPIED_FILES:
            content[rel] = self.copied(rel)
        content.update(files or {})
        self.seed.mkdir()
        git("init", "-q", "-b", "master", cwd=self.seed)
        git("config", "core.autocrlf", "false", cwd=self.seed)
        self.write_files(self.seed, content)
        git("add", "-A", cwd=self.seed)
        git(*FIXTURE_IDENT, "commit", "-q", "-m", "fixture", cwd=self.seed)
        git("clone", "-q", "--bare", str(self.seed), str(self.remote))
        git("remote", "add", "origin", str(self.remote), cwd=self.seed)

    def seed_checkout(self):
        """~/.claude as an earlier run leaves it: a clean checkout with rules/local.md and a git identity,
        so a run asks nothing but the offers."""
        git("clone", "-q", "-c", "core.autocrlf=false", "--branch", "master", str(self.remote), str(self.target))
        git("-C", str(self.target), "config", "user.name", "Test User")
        git("-C", str(self.target), "config", "user.email", "test@example.com")
        self.write_files(self.target, {"rules/local.md": "# Machine-local\nThis machine: Test box.\n"})

    def push_change(self, files, message="fixture change"):
        """Commit `files` in seed and push them to remote.git."""
        self.write_files(self.seed, files)
        git("add", "-A", cwd=self.seed)
        git(*FIXTURE_IDENT, "commit", "-q", "-m", message, cwd=self.seed)
        git("push", "-q", "origin", "master", cwd=self.seed)

    @staticmethod
    def write_files(base, files):
        for rel, data in files.items():
            path = Path(base) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)

    def set_global_identity(self, name, email):
        lines = ["[user]"]
        if name:
            lines.append("\tname = " + name)
        if email:
            lines.append("\temail = " + email)
        self.gitconfig.write_text("\n".join(lines) + "\n" if len(lines) > 1 else "", encoding="utf-8")

    # --- fake claude --------------------------------------------------------
    def fake_claude(self, plugins=(), marketplaces=("claude-plugins-official",), fail=(), installed=True):
        """Write the fake CLI's state; with `installed`, put a logging `claude` (sh script + claude.cmd) in bin/.
        Without it the program appears only when a fake Claude Code installer runs."""
        self.claude_state.write_text(json.dumps({"plugins": list(plugins), "marketplaces": list(marketplaces),
                                                 "fail": list(fail)}), encoding="utf-8")
        if installed:
            ft.write_claude_stub(self.bin)

    def claude_calls(self):
        if not self.claude_log.is_file():
            return []
        return self.claude_log.read_text(encoding="utf-8").splitlines()

    def claude_plugins(self):
        return json.loads(self.claude_state.read_text(encoding="utf-8"))["plugins"]

    def claude_paths(self):
        """The PATH the fake claude saw on each call."""
        return self.read_log(self.path_log)

    # --- fake tools ---------------------------------------------------------
    def fake_tool(self, name, code=0):
        """Put a logging fake `name` (sh script + .cmd) in bin/. A fake winget, apt-get, dnf, npm or dotnet
        also creates what it installs (see fake_tool.py). A fake sudo logs, then runs its arguments."""
        if name == "sudo":
            stub = self.bin / "sudo"
            stub.write_bytes(b'#!/bin/sh\necho "sudo $*" >> "$FAKE_TOOL_LOG"\nexec "$@"\n')
            stub.chmod(0o755)
        else:
            ft.write_stub_pair(self.bin, name, code)

    @staticmethod
    def read_log(path):
        return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []

    def tool_calls(self):
        return self.read_log(self.tool_log)

    def stdin_reads(self):
        """(program, bytes it read from the installer's stdin) for each fake that ran."""
        return [(line.rsplit(" ", 1)[0], int(line.rsplit(" ", 1)[1])) for line in self.read_log(self.stdin_log)]

    def web_requests(self):
        """Every URL asked of the fake web (curl or Invoke-RestMethod), in order."""
        return self.read_log(self.web_log)

    def ps_calls(self):
        """The command line of each child PowerShell install.sh started."""
        return self.read_log(self.ps_log)

    # --- fake web -----------------------------------------------------------
    def serve(self, url, body, status=200, partial=False, action=None):
        """Answer `url` with `body`. `partial` cuts the transfer; `action` is what a fake PowerShell does
        with the script (see fake_tool.script)."""
        web = self.root / "web"
        web.mkdir(exist_ok=True)
        state = json.loads(self.web_state.read_text(encoding="utf-8")) if self.web_state.is_file() else {}
        path = web / ("%d.bin" % len(state))
        path.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
        state[url] = {"file": str(path), "status": status, "partial": partial, "action": action}
        self.web_state.write_text(json.dumps(state), encoding="utf-8")

    @staticmethod
    def script_body(action):
        return '#!/bin/sh\nexec "%s" "%s" script 0 %s "$@"\n' % (ft.PY, ft.THIS, action)

    def serve_claude(self):
        """claude.ai's installers: install.sh (Linux, macOS) and install.ps1 (Windows PowerShell)."""
        self.serve("https://claude.ai/install.sh", self.script_body("claude"))
        self.serve("https://claude.ai/install.ps1", "& '%s' '%s' script 0 claude\n" % (sys.executable, ft.THIS),
                   action="claude")

    def serve_deno(self):
        self.serve("https://deno.land/install.sh", self.script_body("deno"))

    NODE_BASE = "https://nodejs.org/dist/latest-v24.x/"

    def serve_node(self, version="24.99.0", checksum=True, partial=False, tarball=True):
        """The Node.js 24 LTS directory: SHASUMS256.txt and linux-x64 / linux-arm64 .tar.gz files.
        `checksum` False lists a wrong hash, `partial` cuts the tarball's transfer, `tarball` False leaves it out."""
        lines = []
        for arch in ("arm64", "x64"):
            name = "node-v%s-linux-%s.tar.gz" % (version, arch)
            data = node_tarball(version, arch)
            digest = hashlib.sha256(data).hexdigest() if checksum else "0" * 64
            lines.append("%s  %s" % (digest, name))
            lines.append("%s  %s" % (hashlib.sha256(name.encode("utf-8")).hexdigest(),
                                     name.replace(".tar.gz", ".tar.xz")))
            if tarball:
                self.serve(self.NODE_BASE + name, data, partial=partial)
        lines.append("%s  node-v%s-win-x64.zip" % ("1" * 64, version))
        self.serve(self.NODE_BASE + "SHASUMS256.txt", "\n".join(lines) + "\n")
        index = "".join('<a href="%s">%s</a>\n' % (n, n) for n in
                        ["SHASUMS256.txt"] + [l.split("  ")[1] for l in lines])
        self.serve(self.NODE_BASE, "<html><body><pre>\n" + index + "</pre></body></html>\n")

    # --- PATH ---------------------------------------------------------------
    def path_dirs(self):
        dirs = [self.bin] + [self.root / "present" / name for name in PRESENT] + [self.shield]
        if IS_WINDOWS:
            dirs += [self.shield_exe, self.appdata / "npm"]
        return [str(d) for d in dirs] + system_dirs()

    def shadow_dir(self, directory, names):
        """A copy of `directory` without `names`, or None when nothing would be left."""
        entries = [e for e in os.listdir(directory) if e not in names]
        if not entries:
            return None
        shadow = tempfile.mkdtemp(prefix="path-", dir=self.root)
        for entry in entries:
            src = os.path.join(directory, entry)
            if IS_WINDOWS:
                shutil.copy2(src, os.path.join(shadow, entry))
            else:
                os.symlink(src, os.path.join(shadow, entry))
        return shadow

    def env_without(self, *tools):
        """env() with `tools` hidden from PATH, except in bin/ and where a run installed them (appdata/npm).
        A shield or present-program directory, or a Linux system directory, that holds one is replaced by a
        copy without it; a Windows directory outside the sandbox is dropped, except Git's own, where Git
        Bash instead gets shell functions (BASH_ENV) that report the tool missing."""
        env = self.env()
        names = {t + ext for t in tools for ext in ("", ".exe", ".cmd")}
        git_dirs = system_dirs()[1:] if IS_WINDOWS else []
        dirs = []
        masked = []
        stubs = [str(self.shield), str(self.shield_exe), str(self.root / "present")]
        for d in env["PATH"].split(os.pathsep):
            if d == str(self.bin) or not any(os.path.isfile(os.path.join(d, n)) for n in names):
                dirs.append(d)
            elif d in git_dirs:
                masked += [t for t in tools if any(os.path.isfile(os.path.join(d, t + e)) for e in ("", ".exe"))]
                dirs.append(d)
            elif str(d).startswith(str(self.root)) and not any(str(d).startswith(s) for s in stubs):
                dirs.append(d)   # where a run installed a program, e.g. %APPDATA%\npm
            elif str(d).startswith(str(self.root)) or not IS_WINDOWS:
                shadow = self.shadow_dir(d, names)
                if shadow:
                    dirs.append(shadow)
        env["PATH"] = os.pathsep.join(dirs)
        if masked:
            env["BASH_ENV"] = self.write_mask(sorted(set(masked)))
        return env

    def write_mask(self, tools):
        """A BASH_ENV file making each of `tools` look uninstalled to `command -v` and to a call, until a
        fake of that name appears in bin/."""
        self.mask_count += 1
        lines = []
        for t in tools:
            lines.append('%s() { if [ -f "$FAKE_BIN/%s" ]; then "$FAKE_BIN/%s" "$@"; else echo "%s: command not found" >&2; return 127; fi; }'
                         % (t, t, t, t))
        cases = "|".join(tools)
        lines.append('command() { if [ "${1:-}" = "-v" ]; then case "${2:-}" in %s) [ -f "$FAKE_BIN/${2}" ] || return 1;; esac; fi; builtin command "$@"; }' % cases)
        path = self.root / ("mask-%d.sh" % self.mask_count)
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        return path.as_posix()

    def new_terminal(self, env, extra_dirs=()):
        """`env` as a new terminal would have it: what installers put on the registry PATH, and `extra_dirs`
        (what ~/.bashrc adds), at the end of PATH."""
        env = dict(env)
        parts = env["PATH"].split(os.pathsep)
        persisted = self.user_path.read_text(encoding="utf-8").strip().split(";") if self.user_path.is_file() else []
        add = [d for d in persisted + [str(d) for d in extra_dirs] if d and d not in parts]
        env["PATH"] = os.pathsep.join(parts + add)
        return env

    # --- running the installer ----------------------------------------------
    def env(self, **overrides):
        env = dict(os.environ)
        for key in ("ABC_CLAUDE_REPO", "CLAUDE_CONFIG_DIR", "ABC_CLAUDE_MANAGED_PATHS", "GIT_DIR",
                    "GIT_WORK_TREE", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "CI", "GH_TOKEN", "GITHUB_TOKEN",
                    "NPM_CONFIG_PREFIX", "DENO_INSTALL", "DOTNET_ROOT", "BASH_ENV", "ENV"):
            env.pop(key, None)
        linux = self.flavour == "linux"
        shown = (lambda p: Path(p).as_posix()) if linux else str
        env.update({
            "HOME": shown(self.home),
            "USERPROFILE": shown(self.home),
            "CLAUDE_CONFIG_DIR": shown(self.target),
            "ABC_CLAUDE_REPO": shown(self.remote),
            "ABC_CLAUDE_MANAGED_PATHS": str(self.no_managed),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
            "GIT_TERMINAL_PROMPT": "0",
            "FAKE_CLAUDE_LOG": str(self.claude_log),
            "FAKE_CLAUDE_STATE": str(self.claude_state),
            "FAKE_PATH_LOG": str(self.path_log),
            "FAKE_TOOL_LOG": str(self.tool_log),
            "FAKE_STDIN_LOG": str(self.stdin_log),
            "FAKE_WEB_LOG": str(self.web_log),
            "FAKE_WEB_STATE": str(self.web_state),
            "FAKE_PS_LOG": str(self.ps_log),
            "FAKE_USER_PATH": str(self.user_path),
            "FAKE_PLATFORM": "linux" if linux or not IS_WINDOWS else "windows",
            "FAKE_UID": str(self.uid),
            "FAKE_BIN": Path(self.bin).as_posix(),
            "FAKE_PYTHON": sys.executable,
            "FAKE_WEB_PY": str(TESTS_DIR / "fake_web.py"),
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "ALL_PROXY": "http://127.0.0.1:9",
            "PATH": os.pathsep.join(self.path_dirs()),
        })
        if IS_WINDOWS:
            env.update({
                "APPDATA": str(self.appdata),
                "LOCALAPPDATA": str(self.localappdata),
                "PROGRAMFILES": str(self.pf),
                "PROGRAMW6432": str(self.pf),
                "MSYSTEM": "MINGW64",
                "PSModuleAnalysisCachePath": PS_CACHE,
            })
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = str(value)
        return env

    def run(self, interp, *args, script_dir=None, stdin="", env=None, timeout=300, close_stdin=False):
        """Run the installer from `script_dir` (default downloads/) under `interp`. `close_stdin` (sh only)
        closes file descriptor 0 instead of leaving an empty pipe."""
        prefix = interpreter_command(interp)
        if prefix is None:
            raise AssertionError(interp + " is not available")
        base = Path(script_dir) if script_dir else self.downloads
        if interp == "sh":
            script = str(base / "install.sh").replace("\\", "/")
        else:
            script = str(base / "install.ps1")
        flags = [translate_flag(a, interp) for a in args]
        if close_stdin:
            argv = prefix + ["-c", 'exec 0<&-; exec "$0" "$@"', prefix[0], script] + flags
        else:
            argv = prefix + [script] + flags
        proc = subprocess.run(argv, input=stdin, capture_output=True, encoding="utf-8", errors="replace",
                              env=env if env is not None else self.env(), cwd=str(self.root), timeout=timeout)
        return Result(proc)


# --- assertions helpers -------------------------------------------------------
def snapshot(path):
    """{relative path: bytes} for every file under `path`, including .git."""
    out = {}
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            full = Path(dirpath) / name
            out[full.relative_to(path).as_posix()] = full.read_bytes()
    return out


def backups(path):
    """Relative paths of *.bak.<14 digits> files under `path`, outside .git."""
    pattern = re.compile(r"\.bak\.\d{14}$")
    return sorted(rel for rel in snapshot(path) if not rel.startswith(".git/") and pattern.search(rel))


def tracked_files(path):
    return [line for line in git("-C", str(path), "ls-files").splitlines() if line]
