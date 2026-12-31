"""The pinned engine: its start with one closed list of options, its stop, and one answer from a list of numbers."""

import http.client
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import owner
from .tokens import EngineAnswerRefused

HOST = "127.0.0.1"
# No option downloads, opens a web page, keeps an earlier prompt or writes a prompt to a log. Tried on the pinned engine on
# 2026-12-30, all but the last: the engine looks for the end of a call only between two batches, and its own 2048 tokens take over half a minute.
FIXED = ("--jinja", "--reasoning", "off", "--no-webui", "--no-slots", "--offline", "--fit", "off", "--no-cache-prompt", "--cache-ram", "0",
         "--slot-prompt-similarity", "0", "--ctx-checkpoints", "0", "--batch-size", "512")
MOST_CHARACTERS = 262144


class EngineFailed(Exception):
    """The engine is away, or gave no usable answer. Its own words are never passed on."""


class NotOurs(EngineFailed):
    """Another program than the engine of this start is on its port, or nobody can say whose the port is. Its text is the word for the log."""


class AnswerRefused(Exception):
    """The engine is well, but its answer holds a mark of thinking and is not given out."""


class Ended(Exception):
    """The call was ended from outside: DEADLINE, CALLER_GONE or STOP."""


class Call:
    """One call's time, its caller, its connection to the engine and its way to be ended. While it is open, a watch closes the way to the engine as soon as one ends."""

    def __init__(self, seconds, gone=lambda: False, begun=None):
        self.end, self.gone, self.cause = (begun or time.monotonic()) + seconds, gone, None
        self.way, self._sock, self._lock, self._over = None, None, threading.Lock(), threading.Event()

    def __enter__(self):
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    def __exit__(self, *_):
        self._over.set()
        self.hang_up()

    def hang_up(self):
        self.use(None)
        way, self.way = self.way, None
        if way is not None:
            way.close()

    def _watch(self):
        while not self._over.wait(max(0.0, min(0.1, self.end - time.monotonic()))):
            if time.monotonic() >= self.end:
                self.stop("DEADLINE")
            elif self.gone():
                self.stop("CALLER_GONE")
            else:
                continue
            return

    def stop(self, cause):
        with self._lock:
            self.cause = self.cause or cause
            self._shut()

    def _shut(self):
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def use(self, sock):
        with self._lock:
            self._sock = sock
            if self.cause and sock is not None:
                self._shut()

    def check(self):
        if self.cause is None and time.monotonic() >= self.end:
            self.stop("DEADLINE")
        if self.cause:
            raise Ended(self.cause)


class Engine:
    def __init__(self, program, model, port, context, places, threads):
        self.port, self.process, self.one = port, None, False
        self.key = secrets.token_hex(32)                    # a new one for each start
        self.command = [str(program), "--model", str(model), "--host", HOST, "--port", str(port), "--ctx-size", str(context * places),
                        "--parallel", str(places), "--threads", str(threads), *FIXED]

    def start(self):
        # The engine also reads options from its environment, so it gets these variables and no other. The key stands here because
        # everybody can read the options in the list of processes, but the variables only this user.
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/"), "LC_ALL": "C.UTF-8", "LLAMA_API_KEY": self.key}
        self.process = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).with_name("leash.py")), *self.command], env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def ended(self):
        return self.process is not None and self.process.poll() is not None

    def stop(self):
        if self.process is None:
            return
        self.process.stdin.close()
        try:
            self.process.wait(7)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(self.process.pid, signal.SIGKILL)      # whatever is left of the two
        except (ProcessLookupError, PermissionError):
            pass
        self.process.wait()

    def loaded(self, call):
        """The engine's own word that it has its model. It is asked without the key, for nobody knows yet who listens there."""
        return self._safely(call, lambda: self._turn(call, self._open(call), "GET", "/health", None, None, lambda r: bool(_well(r).read(65536))))

    def post(self, call):
        return lambda path, body: self._ask(call, "POST", path, body, lambda r: json.loads(r.read()))

    def answer(self, call, ids, tokens, temperature):
        """Text, why it ended, and how many tokens the answer has."""
        body = {"prompt": ids, "max_tokens": tokens, "temperature": temperature, "stream": True, "stream_options": {"include_usage": True}}
        text, finish, usage = self._ask(call, "POST", "/v1/completions", body, _stream)
        if finish not in ("stop", "length"):
            raise EngineFailed()
        read, wrote = usage.get("prompt_tokens"), usage.get("completion_tokens")
        reused = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        if read != len(ids) or type(wrote) is not int or not 1 <= wrote <= tokens or reused != 0:
            raise EngineFailed()          # it did not read our list, used an earlier one, or wrote nothing or too much
        if "<think>" in text or "</think>" in text:
            raise AnswerRefused()
        return text, finish, wrote

    def _ask(self, call, method, path, body, read):
        return self._safely(call, lambda: self._turn(call, self._line(call), method, path, body, self.key, lambda r: read(_well(r))))

    @staticmethod
    def _safely(call, do):
        call.check()
        try:
            return do()
        except NotOurs:
            raise
        except (EngineFailed, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            call.check()                  # says so if it was ended from outside
            raise EngineFailed() from None

    def _line(self, call):
        """The call's connection. Before anything else goes over it, whoever is at its end must refuse a wrong key and then take the right
        one. So a second engine on the port gets no text. All that follows goes over the same connection, to the same program, as long
        as the engine keeps it; one that closes in between gets a new one, and self.one says whether both questions and what follows had one.
        The pinned engine does not keep it (seen on 2026-12-31). What then holds on Linux is the look at the port's owner in _open.
        The route must be one for which the pinned engine asks for the key: tools/server/server-http.cpp lines 338 to 345 leave open only
        /health, /v1/health and the files of its web page. A new pin has to be read for this again."""
        if call.way is None:
            ways = []
            for key, want in ((secrets.token_hex(32), 401), (self.key, 200)):
                ways.append(call.way or self._open(call))
                status = self._turn(call, ways[-1], "GET", "/v1/models", None, key, lambda r: (r.read(), r.status)[1])
                if status in (200, 401) and status != want:
                    raise NotOurs("ENGINE_NOT_OURS")
                if status != want:
                    raise EngineFailed()
            self.one = call.way is ways[0] is ways[1]
        return call.way or self._open(call)

    def _open(self, call):
        way = http.client.HTTPConnection(HOST, self.port, timeout=max(0.1, call.end - time.monotonic()) + 1)
        call.way = way
        way.connect()
        way.auto_open = 0                 # it would open a second one by itself, and nobody would have asked who is there
        call.use(way.sock)
        if owner.KNOWN:                   # for every connection, and before the first byte goes over it
            try:
                owner.check(self.port, self.process.pid)
            except owner.Foreign:
                raise NotOurs("ENGINE_NOT_OURS") from None
            except owner.Unreadable:
                raise NotOurs("ENGINE_PORT_UNREADABLE") from None
        return way

    @staticmethod
    def _turn(call, way, method, path, body, key, read):
        """One question and what read makes of its answer. The connection stays open only if both sides are done with this turn."""
        r = None
        try:
            way.request(method, path, None if body is None else json.dumps(body).encode(),
                        {"Content-Type": "application/json", **({"Authorization": "Bearer " + key} if key else {})})
            r = way.getresponse()
            return read(r)
        finally:
            if r is None or r.will_close or not r.isclosed():
                call.hang_up()


def _well(r):
    if r.status != 200:
        raise EngineFailed()
    return r


def _stream(r):
    text, finish, usage, size = [], None, None, 0
    while line := r.readline(1 << 20):
        line = line.strip()
        if not line or line.startswith(b":"):       # a line with a colon is a sign of life while the engine reads a long text
            continue
        if line == b"data: [DONE]":
            if usage is None:
                break
            return "".join(text), finish, usage
        if not line.startswith(b"data: "):
            break
        event = json.loads(line[6:])
        if "error" in event:
            break
        usage = event.get("usage") or usage
        for choice in event.get("choices", []):
            text.append(choice.get("text") or "")
            size += len(text[-1])
            finish = choice.get("finish_reason") or finish
        if size > MOST_CHARACTERS:
            break
    raise EngineFailed()


__all__ = ["AnswerRefused", "Call", "Ended", "Engine", "EngineAnswerRefused", "EngineFailed", "HOST", "NotOurs"]
