#!/usr/bin/env python3
"""Copies stdin to stdout (container log) and appends every line, prefixed with local date and time, to a daily file.
mitmproxy's own "[time][ip:port]" prefix is replaced by a fixed-width "conn=<port>" column (the client port
identifies the connection; the IP is always the gateway of the container network), "client connect/disconnect"
lines are dropped. No ANSI colors: the files are read in editors (the console log keeps mitmproxy's format).

Usage: logtee.py <directory> <name>   ->   <directory>/<name>-YYYY-MM-DD.log
Files older than LOG_KEEP_DAYS days (default 30, 0 = keep all) are deleted when a new day starts.
If the directory is not writable, the console output continues and a single warning is printed.
Used by the entrypoints of the egress proxy and the git broker (also copied into the broker image).
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path


# mitmproxy prefix "[HH:MM:SS.mmm]" plus optional client address "[ip:port]" (IPv6: "[[::1]:port]").
_MITM_PREFIX = re.compile(rb"^\[\d\d:\d\d:\d\d\.\d{3}\](?:\[((?:\[[^\]]*\]|[^\[\]])+)\])? ?")
_CONN_NOISE = re.compile(rb"^client (connect|disconnect)\s*$")
_CONN_WIDTH = len("conn=") + 5


def _file_line(now: time.struct_time, line: bytes) -> bytes | None:
    """Line for the log file (None = skip): local date and time, conn=<client port> column, message."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S ", now).encode()
    conn = b""
    match = _MITM_PREFIX.match(line)
    if match:
        line = line[match.end():]
        if _CONN_NOISE.match(line):
            return None
        if match.group(1):
            conn = b"conn=" + match.group(1).rsplit(b":", 1)[-1]
    return stamp + conn.ljust(_CONN_WIDTH) + b" " + line


def _prune(directory: Path, name: str, keep_days: int) -> None:
    if keep_days <= 0:
        return
    cutoff = time.time() - keep_days * 86400
    for path in directory.glob(f"{name}-????-??-??.log"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: logtee.py <directory> <name>", file=sys.stderr)
        return 2
    directory, name = Path(sys.argv[1]), sys.argv[2]
    try:
        keep_days = int(os.environ.get("LOG_KEEP_DAYS", "30"))
    except ValueError:
        keep_days = 30
    out = sys.stdout.buffer
    day = None
    file = None
    enabled = True
    while line := sys.stdin.buffer.readline():
        out.write(line)
        out.flush()
        if not enabled:
            continue
        now = time.localtime()
        try:
            if time.strftime("%Y-%m-%d", now) != day:
                day = time.strftime("%Y-%m-%d", now)
                if file:
                    file.close()
                file = open(directory / f"{name}-{day}.log", "ab")
                _prune(directory, name, keep_days)
            entry = _file_line(now, line)
            if entry is not None:
                file.write(entry)
                file.flush()
        except OSError as e:
            enabled = False
            out.write(f"logtee: cannot write {directory}/{name}-*.log ({e}); logging to console only\n".encode())
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
