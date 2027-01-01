"""Whose is the engine's port? On Linux the kernel's own tables say which socket listens there and which process holds it."""

import os
import re
import sys
from pathlib import Path

KNOWN = sys.platform == "linux"           # no other system has these tables; there nobody looks
_LISTENS, _SOCKET = "0A", re.compile(r"socket:\[([0-9]+)\]")


class Foreign(Exception):
    """A program that is not the engine of this start listens on the port, alone or beside it."""


class Unreadable(Exception):
    """The tables do not say it."""


def check(port, leash, proc=Path("/proc")):
    """Every socket that listens on the port, on whatever address, is held by the leash's child, and there is one."""
    try:
        listening = _listeners(port, proc)
        if not listening:                 # we have just reached somebody there
            raise Unreadable()
        held = set()
        for pid in _children(leash, proc):
            held |= _sockets(proc / pid / "fd")
    except (OSError, ValueError, IndexError):
        raise Unreadable() from None
    if not listening <= held:
        raise Foreign()


def _listeners(port, proc):
    found = set()
    for name in ("tcp", "tcp6"):
        try:
            rows = (proc / "net" / name).read_text().splitlines()[1:]
        except FileNotFoundError:
            if name == "tcp":
                raise
            continue                      # a machine without IPv6
        for row in rows:
            part = row.split()
            if int(part[1].rsplit(":", 1)[1], 16) == port and part[3] == _LISTENS:
                found.add(int(part[9]))
    return found


def _children(parent, proc):
    for pid in filter(str.isdigit, os.listdir(proc)):
        try:
            stat = (proc / pid / "stat").read_text(errors="replace")
        except (FileNotFoundError, ProcessLookupError, PermissionError):       # it has ended meanwhile, or is another user's and so not ours
            continue
        if int(stat.rsplit(")", 1)[1].split()[1]) == parent:  # its name comes before, in brackets, and may hold anything
            yield pid


def _sockets(folder):
    found = set()
    for name in os.listdir(folder):
        try:
            hit = _SOCKET.fullmatch(os.readlink(folder / name))
        except FileNotFoundError:         # closed meanwhile
            continue
        if hit:
            found.add(int(hit.group(1)))
    return found
