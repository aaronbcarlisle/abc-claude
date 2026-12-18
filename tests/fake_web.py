"""Fake downloads for the installer tests: no test reaches a real server.

The harness serves a fixed set of URLs from FAKE_WEB_STATE, a JSON object

    {"https://host/path": {"file": "/abs/body", "status": 200, "partial": false, "action": null}}

and every request, served or not, is appended to FAKE_WEB_LOG (one URL a line).
A URL that isn't listed answers 404. Three callers share this module:

    curl mode   fake_web.py curl ARGS...      the `curl` stub first on PATH (no -f needed to fail)
    ps mode     fake_web.py --ps URL OUT|-    the Invoke-RestMethod / Invoke-WebRequest shim in install.ps1
    fetch()     fake_tool.py's child PowerShell, for install.sh on Git Bash

"partial" serves the first half of the body, then fails like a dropped connection.
"""

import json
import os
import sys
from pathlib import Path

# curl options that take a value; the other options are flags.
VALUE_OPTIONS = {"-H", "--header", "-A", "--user-agent", "-e", "--referer", "-u", "--user", "-X", "--request",
                 "-d", "--data", "-w", "--write-out", "-m", "--max-time", "--connect-timeout", "--retry",
                 "--retry-delay", "--proto", "--proto-redir", "--tlsv1.2", "-x", "--proxy", "--cacert", "-T"}
VALUE_LETTERS = set("oHAeuXdwmxT")


def fetch(url):
    """Log the request; return the state entry for `url`, or None for a 404."""
    with open(os.environ["FAKE_WEB_LOG"], "a", encoding="utf-8", newline="\n") as f:
        f.write(url + "\n")
    state_path = Path(os.environ["FAKE_WEB_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    return state.get(url)


def body_of(entry):
    return Path(entry["file"]).read_bytes()


def curl(argv):
    out = None
    remote_name = False
    url = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-o", "--output"):
            out = argv[i + 1]
            i += 2
        elif arg in VALUE_OPTIONS:
            i += 2
        elif arg.startswith("--"):
            i += 1
        elif arg.startswith("-") and len(arg) > 1:
            letters = arg[1:]
            takes = [c for c in letters if c in VALUE_LETTERS]
            if "O" in letters:
                remote_name = True
            if "o" in letters:
                out = argv[i + 1]
            i += 2 if takes else 1
        else:
            url = arg
            i += 1
    entry = fetch(url)
    if entry is None or entry.get("status", 200) != 200:
        status = 404 if entry is None else entry["status"]
        sys.stderr.write("curl: (22) The requested URL returned error: %d\n" % status)
        return 22
    body = body_of(entry)
    partial = entry.get("partial", False)
    if partial:
        body = body[:max(1, len(body) // 2)]
    if remote_name:
        out = url.rstrip("/").rsplit("/", 1)[-1] or "index.html"
    if out and out != "-":
        Path(out).write_bytes(body)
    else:
        sys.stdout.buffer.write(body)
        sys.stdout.buffer.flush()
    if partial:
        sys.stderr.write("curl: (18) transfer closed with outstanding read data remaining\n")
        return 18
    return 0


def ps(url, out):
    entry = fetch(url)
    if entry is None or entry.get("status", 200) != 200 or entry.get("partial", False):
        return 1
    body = body_of(entry)
    if out == "-":
        sys.stdout.buffer.write(body)
        sys.stdout.buffer.flush()
    else:
        Path(out).write_bytes(body)
    return 0


def main(argv):
    if argv[:1] == ["--ps"]:
        return ps(argv[1], argv[2])
    return curl(argv[1:] if argv[:1] == ["curl"] else argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
