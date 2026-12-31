"""The log: one line of JSON for each event, on standard output. A reader who leaves or does not read costs lines, never the program."""

import json
import os
import queue
import select
import threading
import time

_waiting, _lock, _state = queue.Queue(1000), threading.Lock(), {"lost": 0, "writer": None}


def log(event, **fields):
    """Never a text of a call, a value of a setting, a path or a word of the engine. It neither waits nor raises."""
    with _lock:
        if _state["writer"] is None:
            _state["writer"] = threading.Thread(target=_write, daemon=True)
            _state["writer"].start()
        try:
            _waiting.put_nowait(_line(event, fields))
        except queue.Full:
            _state["lost"] += 1


def flush(seconds):
    """Waits until the lines are out, but no longer than this."""
    end = time.monotonic() + seconds
    while _waiting.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.01)


def _line(event, fields):
    return (json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, **fields}) + "\n").encode()


def _write():
    while True:
        data = _waiting.get()
        with _lock:
            lost, _state["lost"] = _state["lost"], 0
        if lost:
            data = _line("LOG_LINES_LOST", {"lines": lost}) + data
        try:
            while data:
                try:
                    data = data[os.write(1, data):]
                except BlockingIOError:   # an output that does not wait by itself; here waiting harms nobody
                    select.select([], [1], [])
        except OSError:
            with _lock:
                _state["lost"] += lost + 1
        _waiting.task_done()
