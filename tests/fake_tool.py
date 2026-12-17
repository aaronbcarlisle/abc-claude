"""Fake package manager or program for the installer tests.

The harness puts stubs that run `fake_tool.py NAME EXIT_CODE ARGS...` first on
PATH. Each call is appended to FAKE_TOOL_LOG. A successful `winget install`
also puts an empty stub of each installed program next to the fakes, so the
installer finds it on PATH afterwards.
"""

import os
import sys
from pathlib import Path

WINGET_TOOLS = {"Gyan.FFmpeg": ("ffmpeg", "ffprobe"), "yt-dlp.yt-dlp": ("yt-dlp",), "DenoLand.Deno": ("deno",)}


def main(name, code, args):
    log = Path(os.environ["FAKE_TOOL_LOG"])
    with open(log, "a", encoding="utf-8", newline="\n") as f:
        f.write(" ".join([name] + args) + "\n")
    if name == "sudo":
        return os.spawnvp(os.P_WAIT, args[0], args)
    if name == "winget" and code == 0:
        for tool in WINGET_TOOLS[args[args.index("--id") + 1]]:
            (log.parent / "bin" / (tool + ".cmd")).write_bytes(b"@exit /b 0\r\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), sys.argv[3:]))
