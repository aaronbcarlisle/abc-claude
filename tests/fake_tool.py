"""Fake package manager or program for the installer tests.

The harness puts stubs that run `fake_tool.py NAME EXIT_CODE ARGS...` first on
PATH. Each call is appended to FAKE_TOOL_LOG (version queries are not), and the
bytes it read from stdin to FAKE_STDIN_LOG. A successful install puts stubs of
the programs it installs where the real one would, so the installer finds them:

    winget      media tools in bin/; gh, Node.js and the .NET SDK under %ProgramFiles%, and Python
                under %LOCALAPPDATA%, with their directories added to the fake registry PATH (FAKE_USER_PATH)
    apt-get     system packages in bin/ (dnf and yum behave the same)
    npm         install -g pyright: under --prefix/bin, or %APPDATA%\\npm without --prefix on Windows
                and an EACCES failure on Linux; fails when node isn't on PATH
    dotnet      tool install csharp-ls: under ~/.dotnet/tools, and only at --version 0.28.0
    powershell  the child PowerShell install.sh starts on Git Bash: runs the fake claude.ai
                installer, or answers a PATH query from the fake registry
    script      the body of a downloaded installer (claude.ai, deno.land): `fake_tool.py script 0 ACTION ARGS...`
"""

import os
import re
import sys
from pathlib import Path

import fake_web

THIS = str(Path(__file__).resolve()).replace("\\", "/")
CLAUDE = str(Path(__file__).resolve().with_name("fake_claude.py")).replace("\\", "/")
PY = sys.executable.replace("\\", "/")
IS_LINUX = os.environ.get("FAKE_PLATFORM") == "linux"

# Packages apt-get and dnf install, and the programs each one brings.
SYSTEM_PACKAGES = {
    "gh": ("gh",),
    "nodejs": ("node", "npm", "npx"),
    "npm": ("npm",),
    "dotnet-sdk-10.0": ("dotnet",),
    "unzip": ("unzip",),
    "python-is-python3": ("python",),
    "ffmpeg": ("ffmpeg", "ffprobe"),
    "pipx": ("pipx",),
}
MEDIA_WINGET = {"Gyan.FFmpeg": ("ffmpeg", "ffprobe"), "yt-dlp.yt-dlp": ("yt-dlp",), "DenoLand.Deno": ("deno",)}
VERSION_QUERIES = (["--version"], ["-v"], ["-V"], ["-version"], ["version"], ["--list-sdks"])
VERSIONS = {"node": "v24.99.0", "dotnet": "10.0.100"}


# --- stubs --------------------------------------------------------------------
def write_stub(directory, name, sh_body, cmd_body):
    """A sh script `name` and a `name.cmd`, so both Git Bash and PowerShell find it."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    sh = directory / name
    sh.write_bytes(("#!/bin/sh\n" + sh_body + "\n").encode("utf-8"))
    sh.chmod(0o755)
    (directory / (name + ".cmd")).write_bytes(("@echo off\r\n" + cmd_body + "\r\nexit /b %ERRORLEVEL%\r\n").encode("utf-8"))


def write_stub_pair(directory, name, code=0):
    """A stub that runs this file as `name`, with exit code `code` for its installs."""
    exe = sys.executable
    if name == "python":
        write_stub(directory, name, 'exec "%s" "$@"' % PY, '"%s" %%*' % exe)
    else:
        write_stub(directory, name, 'exec "%s" "%s" %s %d "$@"' % (PY, THIS, name, code),
                   '"%s" "%s" %s %d %%*' % (exe, THIS, name, code))


def write_script_stub(directory, name, script, *lead):
    """A stub that runs another script of the tests dir, `lead` arguments first."""
    script = str(Path(__file__).resolve().with_name(script))
    posix = script.replace("\\", "/")
    lead_text = "".join(" " + arg for arg in lead)
    write_stub(directory, name, 'exec "%s" "%s"%s "$@"' % (PY, posix, lead_text),
               '"%s" "%s"%s %%*' % (sys.executable, script, lead_text))


def write_claude_stub(directory):
    write_stub(directory, "claude", 'exec "%s" "%s" "$@"' % (PY, CLAUDE), '"%s" "%s" %%*' % (sys.executable, CLAUDE))


# --- environment --------------------------------------------------------------
def root():
    return Path(os.environ["FAKE_TOOL_LOG"]).parent


def home():
    return Path(os.environ.get("USERPROFILE") or os.environ["HOME"])


def append(var, line):
    with open(os.environ[var], "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")


def on_path(name):
    for directory in os.environ["PATH"].split(os.pathsep):
        if directory and any(os.path.isfile(os.path.join(directory, name + ext)) for ext in ("", ".cmd", ".exe")):
            return True
    return False


def user_path():
    path = Path(os.environ["FAKE_USER_PATH"])
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def add_user_path(*dirs):
    entries = [e for e in user_path().split(";") if e]
    entries += [str(d) for d in dirs if str(d) not in entries]
    Path(os.environ["FAKE_USER_PATH"]).write_text(";".join(entries), encoding="utf-8")


def read_stdin():
    # Windows PowerShell with a UTF-8 $OutputEncoding (as on GitHub's runners) sends `$null | exe` a lone BOM.
    data = sys.stdin.buffer.read() if sys.stdin and not sys.stdin.isatty() else b""
    return data.removeprefix(b"\xef\xbb\xbf")


# --- the fakes ----------------------------------------------------------------
def install_system_packages(args):
    if "install" not in args:
        return
    for pkg in [a for a in args[args.index("install") + 1:] if not a.startswith("-")]:
        for program in SYSTEM_PACKAGES.get(pkg, ()):
            write_stub_pair(root() / "bin", program)


def winget_install(package):
    pf = Path(os.environ["PROGRAMFILES"])
    if package in MEDIA_WINGET:
        for tool in MEDIA_WINGET[package]:
            write_stub_pair(root() / "bin", tool)
    elif package == "GitHub.cli":
        write_stub_pair(pf / "GitHub CLI", "gh")
        add_user_path(pf / "GitHub CLI")
    elif package == "OpenJS.NodeJS.LTS":
        for tool in ("node", "npm", "npx"):
            write_stub_pair(pf / "nodejs", tool)
        add_user_path(pf / "nodejs", Path(os.environ["APPDATA"]) / "npm")
    elif package == "Microsoft.DotNet.SDK.10":
        write_stub_pair(pf / "dotnet", "dotnet")
        add_user_path(pf / "dotnet", home() / ".dotnet" / "tools")
    elif package == "Python.Python.3.13":
        python_dir = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Python" / "Python313"
        write_stub_pair(python_dir, "python")
        add_user_path(python_dir)


def npm(args, code):
    if args[:1] != ["install"]:
        return code
    prefix = None
    packages = []
    global_install = False
    rest = args[1:]
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--prefix":
            prefix = rest[i + 1]
            i += 1
        elif arg.startswith("--prefix="):
            prefix = arg.split("=", 1)[1]
        elif arg in ("-g", "--global"):
            global_install = True
        elif not arg.startswith("-"):
            packages.append(arg)
        i += 1
    if code:
        sys.stderr.write("npm ERR! fake failure\n")
        return code
    if not on_path("node"):
        sys.stderr.write("/usr/bin/env: 'node': No such file or directory\n")
        return 127
    if not global_install:
        return 0
    if prefix:
        bindir = Path(prefix) / "bin"
    elif not IS_LINUX:
        bindir = Path(os.environ["APPDATA"]) / "npm"
    else:
        sys.stderr.write("npm ERR! code EACCES\nnpm ERR! permission denied, access '/usr/lib/node_modules'\n")
        return 243
    if "pyright" in packages:
        for tool in ("pyright", "pyright-langserver"):
            write_stub_pair(bindir, tool)
    return 0


def dotnet(args, code):
    if args[:2] != ["tool", "install"]:
        return code
    if code:
        return code
    if "csharp-ls" not in args:
        return 0
    if "-g" not in args and "--global" not in args:
        sys.stderr.write("error: tool-path or global is required\n")
        return 1
    version = None
    for i, arg in enumerate(args):
        if arg == "--version" and i + 1 < len(args):
            version = args[i + 1]
        elif arg.startswith("--version="):
            version = arg.split("=", 1)[1]
    if version != "0.28.0":
        sys.stderr.write("error: csharp-ls (latest) needs a newer .NET SDK than 10\n")
        return 1
    write_stub_pair(home() / ".dotnet" / "tools", "csharp-ls")
    return 0


def script(action, args):
    """The body of a downloaded installer."""
    append("FAKE_TOOL_LOG", "script:%s CI=%s %s" % (action, os.environ.get("CI", ""), " ".join(args)))
    append("FAKE_STDIN_LOG", "script:%s %d" % (action, len(read_stdin())))
    if action == "claude":
        write_claude_stub(home() / ".local" / "bin")
        return 0
    if action == "deno":
        if "CI" not in os.environ:
            sys.stderr.write("deno installer: would open a prompt on /dev/tty\n")
            return 1
        write_stub_pair(home() / ".deno" / "bin", "deno")
        return 0
    sys.stderr.write("fake script: unknown action %s\n" % action)
    return 1


def powershell(args):
    """The child PowerShell of install.sh on Git Bash."""
    text = " ".join(args)
    append("FAKE_PS_LOG", text)
    append("FAKE_STDIN_LOG", "powershell %d" % len(read_stdin()))
    if "claude.ai" in text:
        match = re.search(r"https://claude\.ai/install\.ps1", text)
        entry = fake_web.fetch(match.group(0)) if match else None
        if entry is None or entry.get("status", 200) != 200 or entry.get("partial", False):
            sys.stderr.write("irm : Unable to connect to the remote server\n")
            return 1
        return script(entry["action"], [])
    # Any other command is a PATH query: the machine PATH is empty.
    print(user_path())
    return 0


def main(name, code, args):
    if name == "script":
        return script(args[0], args[1:])
    if name in ("powershell", "pwsh"):
        return powershell(args)
    if args in VERSION_QUERIES:
        if args == ["--list-sdks"]:
            print("10.0.100 [/usr/share/dotnet/sdk]")
        else:
            print(VERSIONS.get(name, "1.0.0"))
        return 0
    stdin_bytes = len(read_stdin())
    append("FAKE_TOOL_LOG", " ".join([name] + args))
    append("FAKE_STDIN_LOG", "%s %d" % (name, stdin_bytes))
    if name in ("apt-get", "dnf", "yum"):
        if code == 0:
            install_system_packages(args)
        return code
    if name == "winget":
        if code == 0 and "install" in args:
            winget_install(args[args.index("--id") + 1])
        return code
    if name == "npm":
        return npm(args, code)
    if name == "dotnet":
        return dotnet(args, code)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), sys.argv[3:]))
