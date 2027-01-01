"""The service's own proof of its engine, its log and the end of a connection, without a process or a port."""

import json
import os
import queue
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import QUESTION  # noqa: E402

from planeon_model.service import app, engine, lines, owner, request  # noqa: E402


class Engineless:
    """An engine for the tests of the watch: it answers, or hangs until the call ends."""

    def __init__(self):
        self.hangs, self.takes, self.asked, self.proofs, self.one, self.fails = False, 0.0, [], 0, True, 0

    def ended(self):
        return False

    def loaded(self, _call):
        return True

    def post(self, _call):
        return None

    def stop(self):
        pass

    def answer(self, call, ids, tokens, _heat):
        self.asked.append(tokens)
        self.proofs += tokens == 1
        if self.fails:
            self.fails -= 1
            raise engine.EngineFailed()
        begun = time.monotonic()
        while self.hangs or time.monotonic() < begun + self.takes:
            if time.monotonic() > begun + 20:
                raise AssertionError("a call without an end")       # else a lost end would stop the tests for ever
            call.check()
            time.sleep(0.01)
        return "yes", "stop", 1


class Watch(unittest.TestCase):
    """The service's own proof and its callers, with short times and without processes."""

    def service(self, after=0.5, limit=5.0, places=1):
        self.lines = []
        for name, value in (("PROOF_AFTER", after), ("PROOF_LIMIT", limit), ("log", lambda event, **more: self.lines.append((event, more)))):
            p = mock.patch.object(app, name, value)
            p.start()
            self.addCleanup(p.stop)
        s = app.Service(SimpleNamespace(answersAtOnce=places, contextTokens=1000, modelName="qwen3-8b"))
        s.engine, s.list = Engineless(), SimpleNamespace(chat=lambda _post, _messages: [1])
        t = threading.Thread(target=s._keep, daemon=True)
        with mock.patch.object(s, "_first_start", return_value=True):
            t.start()
            self.until(lambda: s.ready)
        self.addCleanup(t.join, 5)
        self.addCleanup(s.stopping.set)
        return s

    def until(self, what, seconds=5):
        end = time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, "did not happen")
            time.sleep(0.01)

    def call(self, s, rid="a", seconds=5.0):
        try:
            s.answer(rid, seconds, time.monotonic(), lambda: False, json.dumps(QUESTION).encode())
            return 200
        except request.Refused as x:
            return x.args[0]

    def test_an_idle_engine_is_asked_again_and_again(self):
        s = self.service(after=0.2)
        self.until(lambda: s.engine.proofs >= 4)
        s.engine.hangs = True
        self.until(lambda: not s.ready, 8)

    def test_the_proof_costs_no_caller_its_answer(self):
        s = self.service(after=0.2)
        s.engine.takes = 0.5
        seen = s.engine.proofs
        self.until(lambda: s.engine.proofs > seen)
        self.assertEqual(self.call(s), 200, "one place, and the proof has it")
        s.engine.takes = 2.0
        seen = s.engine.proofs
        self.until(lambda: s.engine.proofs > seen)
        begun = time.monotonic()
        self.assertEqual(self.call(s, seconds=0.1), 504)
        self.assertLess(time.monotonic() - begun, 1, "it waits within its own time only")

    def test_a_call_that_waits_for_a_proof_hears_when_it_fails(self):
        s = self.service(after=0.2, limit=0.6)
        s.engine.hangs = True
        seen = s.engine.proofs
        self.until(lambda: s.engine.proofs > seen)
        begun = time.monotonic()
        self.assertEqual(self.call(s), 503)
        self.assertLess(time.monotonic() - begun, 2, "not its whole time")

    def test_an_answer_makes_good_for_a_call_that_ran_out_of_time(self):
        s = self.service()
        s.engine.hangs = True
        self.assertEqual(self.call(s, seconds=0.1), 504)
        s.engine.hangs = False
        self.assertEqual(self.call(s), 200)
        s.engine.takes, went = 1.5, []
        t = threading.Thread(target=lambda: went.append(self.call(s)))
        t.start()
        while t.is_alive():
            self.assertTrue(s.ready, "one long answer is no silence")
            time.sleep(0.02)
        self.assertEqual(went, [200])

    def test_a_long_answer_after_a_call_that_ran_out_of_time_is_no_silence(self):
        """Seen with the real engine on 2026-12-31: it was reading a long question, and the service refused the next caller."""
        s = self.service()
        s.engine.hangs = True
        self.assertEqual(self.call(s, seconds=0.1), 504)
        s.engine.hangs, s.engine.takes, went = False, 1.5, []
        t = threading.Thread(target=lambda: went.append(self.call(s)))
        t.start()
        while t.is_alive():
            self.assertTrue(s.ready)
            time.sleep(0.02)
        self.assertEqual((went, self.call(s, "b")), ([200], 200))

    def test_after_a_long_time_without_an_answer_the_proof_goes_before_the_next_caller(self):
        s = self.service()
        s.engine.hangs = True
        self.assertEqual(self.call(s, seconds=0.8), 504)
        s.engine.hangs, seen = False, len(s.engine.asked)
        self.assertEqual(self.call(s), 200, "it waits for the proof and then has its answer")
        self.assertEqual(s.engine.asked[seen:], [1, 50])
        self.assertTrue(s.ready)
        self.assertNotIn("NOT_READY", [event for event, _ in self.lines])

    def test_after_a_call_that_the_engine_failed_the_proof_goes_before_the_next_caller(self):
        s = self.service(after=60)
        s.engine.fails, seen = 1, len(s.engine.asked)
        self.assertEqual((self.call(s), self.call(s, "b")), (503, 200))
        self.assertEqual(s.engine.asked[seen:], [50, 1, 50])

    def test_ready_goes_while_callers_keep_coming_and_none_is_answered(self):
        s = self.service(limit=0.6)
        s.engine.hangs = True
        halt, got = threading.Event(), []

        def caller(n):
            while not halt.is_set():
                got.append(self.call(s, "c%d" % n, 0.15))
        many = [threading.Thread(target=caller, args=(n,)) for n in range(3)]
        for t in many:
            t.start()
        try:
            self.until(lambda: not s.ready)
            self.until(lambda: 503 in got)
            s.engine.hangs = False
            self.until(lambda: s.ready, 8)
            self.until(lambda: 200 in got)
        finally:
            halt.set()
            for t in many:
                t.join()


class Log(unittest.TestCase):
    """Whoever writes a line does not wait and does not fail."""

    def test_lines_that_find_no_place_are_counted_and_not_waited_for(self):
        out = []
        with mock.patch.multiple(lines, _waiting=queue.Queue(3), _state={"lost": 0, "writer": "none yet"}), \
                mock.patch.object(lines.os, "write", lambda _where, data: out.append(data) or len(data)):
            five = threading.Thread(target=lambda: [lines.log("X", n=n) for n in range(5)], daemon=True)
            five.start()
            five.join(3)
            self.assertFalse(five.is_alive(), "it waits")
            threading.Thread(target=lines._write, daemon=True).start()
            lines.flush(3)
        got = [json.loads(x) for x in b"".join(out).splitlines()]
        self.assertEqual([(g["event"], g.get("lines"), g.get("n")) for g in got],
                         [("LOG_LINES_LOST", 2, None), ("X", None, 0), ("X", None, 1), ("X", None, 2)])

    def test_lines_that_cannot_be_written_are_counted_too(self):
        out, faults = [], [BrokenPipeError, BrokenPipeError, BlockingIOError]

        def write(_where, data):
            if faults:
                raise faults.pop(0)
            out.append(data)
            return len(data)
        with mock.patch.multiple(lines, _waiting=queue.Queue(9), _state={"lost": 0, "writer": "none yet"}), \
                mock.patch.object(lines.os, "write", write), mock.patch.object(lines.select, "select"):
            for n in range(3):
                lines.log("X", n=n)
            threading.Thread(target=lines._write, daemon=True).start()
            lines.flush(3)
        got = [json.loads(x) for x in b"".join(out).splitlines()]
        self.assertEqual([(g["event"], g.get("lines"), g.get("n")) for g in got], [("LOG_LINES_LOST", 2, None), ("X", None, 2)])


class Slots(unittest.TestCase):
    def test_a_thread_that_cannot_start_keeps_no_slot(self):
        """Else a port would take nobody any more after 64 such moments."""
        s = object.__new__(app._Server)       # without its port
        s.slots = threading.BoundedSemaphore(1)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    s.process_request(mock.Mock(), ("made-up", 0))
        self.assertTrue(s.slots.acquire(blocking=False))


class Head(unittest.TestCase):
    """Nobody makes the program hold more than 65,536 bytes before it has looked at a key: the request line and all headers count together."""

    def said(self, handler, method, path, size):
        """What a request whose head has so many bytes gets, over a pair of sockets and no port."""
        first = b"%s %s HTTP/1.1\r\n" % (method, path)
        lines = [b"X-%02d: " % n for n in range(8)]
        room, rest = divmod(size - len(first) - 2 - sum(len(x) + 2 for x in lines), len(lines))
        head = first + b"".join(x + b"a" * (room + (rest if n == 0 else 0)) + b"\r\n" for n, x in enumerate(lines)) + b"\r\n"
        self.assertEqual(len(head), size)
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        server = SimpleNamespace(tls=None, service=SimpleNamespace(not_ready=lambda: None, set=SimpleNamespace(callerKey=b"k" * 40)))
        t = threading.Thread(target=handler, args=(ours, ("made-up", 0), server), daemon=True)
        t.start()
        theirs.settimeout(5)
        theirs.sendall(head)
        theirs.shutdown(socket.SHUT_WR)
        got = theirs.recv(65536)
        t.join(5)
        self.assertFalse(t.is_alive())
        return int(got.split()[1])

    def test_the_port_for_health(self):
        self.assertEqual([self.said(app._Health, b"GET", b"/health/ready", n) for n in (65536, 65537, 200000)], [200, 431, 431])

    def test_the_port_for_calls(self):
        self.assertEqual([self.said(app._Calls, b"POST", b"/v1/chat/completions", n) for n in (65536, 65537, 200000)], [401, 431, 431])

    def test_a_body_behind_a_large_head_arrives_whole(self):
        body, got = b'{"a": "' + b"b" * 100000 + b'"}', []
        head = (b"POST /v1/chat/completions HTTP/1.1\r\nPlaneon-Workload-Token: %s\r\nPlaneon-Request-Id: a\r\nContent-Length: %d\r\nX: "
                % (b"k" * 40, len(body)))
        head += b"a" * (65536 - len(head) - 4) + b"\r\n\r\n"
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)

        def answer(_rid, _seconds, _begun, _gone, data):
            got.append(data)
            return {}
        server = SimpleNamespace(tls=None, service=SimpleNamespace(answer=answer, set=SimpleNamespace(callerKey=b"k" * 40)))
        t = threading.Thread(target=app._Calls, args=(ours, ("made-up", 0), server), daemon=True)
        t.start()
        theirs.settimeout(5)
        theirs.sendall(head + body)
        self.assertEqual(theirs.recv(65536).split()[1], b"200")
        theirs.close()
        t.join(5)
        self.assertEqual((len(head), got), (65536, [body]))

    def test_the_first_line_counts_too(self):
        for handler, good in ((app._Health, 404), (app._Calls, 401)):
            self.assertEqual([self.said(handler, b"GET", b"/" + b"a" * n, n + 400) for n in (64000, 70000)], [good, 431])


class PortsOwner(unittest.TestCase):
    """The kernel's tables, laid out in a folder as Linux writes them. That a real one looks like this is for the test on Linux."""

    ENGINE, OTHER = 4711, 4712        # numbers of sockets

    def proc(self, listeners=((ENGINE, "0100007F"),), six=(), engine=True, state="0A"):
        """Process 10 is the leash, 11 the engine with a bracket in its name, 12 somebody else's."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "net").mkdir()
        row = "   0: %s:%04X 00000000:0000 %s 00000000:00000000 00:00000000 00000000  1000        0 %d 1 0000 100 0 0 10 0\n"
        for name, rows in (("tcp", listeners), ("tcp6", six)):
            (root / "net" / name).write_text("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                                             + "".join(row % (address, 8500, state, n) for n, address in rows) + row % ("0100007F", 8501, "0A", 99))
        for pid, parent, name, sockets in ((10, 1, "python3", ()), (11, 10, "a) S 1 (b", (self.ENGINE,)), (12, 1, "other", (self.OTHER,))):
            if pid == 11 and not engine:
                continue
            (root / str(pid) / "fd").mkdir(parents=True)
            (root / str(pid) / "stat").write_text("%d (%s) S %d 10 10 0 -1 4194304 0 0\n" % (pid, name, parent))
            os.symlink("/dev/null", root / str(pid) / "fd" / "0")
            for n, inode in enumerate(sockets, 3):
                os.symlink("socket:[%d]" % inode, root / str(pid) / "fd" / str(n))
        return root

    def test_the_port_of_our_engine(self):
        self.assertIsNone(owner.check(8500, 10, self.proc()))

    def test_somebody_else_listens(self):
        every, mine, other = "00000000", (self.ENGINE, "0100007F"), (self.OTHER, "0100007F")
        for name, how in (("alone", {"listeners": [other]}), ("beside ours", {"listeners": [mine, other]}), ("on every address", {"listeners": [mine, (self.OTHER, every)]}),
                          ("with IPv6", {"six": [(self.OTHER, every * 4)]}), ("ours is away", {"engine": False})):
            with self.subTest(name), self.assertRaises(owner.Foreign):
                owner.check(8500, 10, self.proc(**how))

    def test_tables_that_cannot_be_read(self):
        gone, shut, odd = self.proc(), self.proc(), self.proc()
        (gone / "net" / "tcp").unlink()
        (shut / "11" / "fd").chmod(0)
        self.addCleanup((shut / "11" / "fd").chmod, 0o700)
        (odd / "net" / "tcp").write_text("head\nnothing like a row\n")
        cases = [("no table", gone), ("another form", odd), ("nobody listens", self.proc(listeners=())), ("only a connection", self.proc(state="01"))]
        if os.geteuid():                  # nothing is shut to root
            cases.append(("files of the engine shut", shut))
        for name, root in cases:
            with self.subTest(name), self.assertRaises(owner.Unreadable):
                owner.check(8500, 10, root)
        no_six = self.proc()
        (no_six / "net" / "tcp6").unlink()
        self.assertIsNone(owner.check(8500, 10, no_six), "a machine without IPv6")

    def test_nothing_is_sent_before_the_look_and_a_refusal_has_its_name(self):
        for fault, word in ((owner.Foreign, "ENGINE_NOT_OURS"), (owner.Unreadable, "ENGINE_PORT_UNREADABLE")):
            with self.subTest(word):
                e = engine.Engine("x", "y", 8500, 512, 1, 1)
                e.process = SimpleNamespace(pid=10)
                way, asked = mock.Mock(), []

                def check(port, leash):
                    asked.append((port, leash, way.connect.called))
                    raise fault()
                with mock.patch.object(engine.http.client, "HTTPConnection", return_value=way), mock.patch.object(engine.owner, "KNOWN", True), \
                        mock.patch.object(engine.owner, "check", check):
                    for ask in (e.loaded, lambda call: e.answer(call, [1], 1, 0)):
                        with engine.Call(5) as call, self.assertRaises(engine.NotOurs) as got:
                            ask(call)
                        self.assertEqual(str(got.exception), word)
                self.assertEqual(asked, [(8500, 10, True)] * 2)
                way.request.assert_not_called()


    def test_every_connection_is_looked_at_and_not_only_the_first(self):
        """An engine that closes after each answer, like the pinned one after the wrong key: the third connection would carry the text."""
        looks, sent = [], []

        def way(*_args, **_more):
            w = mock.Mock()
            w.request.side_effect = lambda method, path, body, headers: sent.append((method, path, body))
            w.getresponse.side_effect = lambda: mock.Mock(status=401 if len(sent) == 1 else 200, will_close=True, readline=lambda _most: b"")
            return w

        def check(_port, _leash):
            looks.append(len(sent))
            if len(looks) == 3:
                raise owner.Foreign()
        e = engine.Engine("x", "y", 8500, 512, 1, 1)
        e.process = SimpleNamespace(pid=10)
        with mock.patch.object(engine.http.client, "HTTPConnection", side_effect=way), mock.patch.object(engine.owner, "KNOWN", True), \
                mock.patch.object(engine.owner, "check", check), engine.Call(5) as call, self.assertRaises(engine.NotOurs) as got:
            e.answer(call, [1], 1, 0)
        self.assertEqual((str(got.exception), looks), ("ENGINE_NOT_OURS", [0, 1, 2]))
        self.assertEqual(sent, [("GET", "/v1/models", None)] * 2, "no request with a body")

    def test_the_program_ends_when_the_first_look_fails(self):
        said, e = [], Engineless()
        e.loaded = mock.Mock(side_effect=engine.NotOurs("ENGINE_PORT_UNREADABLE"))
        s = app.Service(SimpleNamespace(answersAtOnce=1))
        s.engine = e
        with mock.patch.object(app, "log", lambda event, **more: said.append(event)):
            t = threading.Thread(target=s._watch, daemon=True)
            t.start()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual((s.code, said, s.ready), (66, ["ENGINE_PORT_UNREADABLE"], False))


class EndOfAConnection(unittest.TestCase):
    def test_the_socket_is_shut_and_never_its_tls(self):
        """Else what another thread writes in that moment would go out in the clear."""
        for name, end in (("too slow", lambda s: app._Handler._too_slow(SimpleNamespace(connection=s))),
                          ("answered", lambda s: app._Handler._drain(SimpleNamespace(connection=s, server=SimpleNamespace(tls=True)))),
                          ("closed", lambda s: app._Server.shutdown_request(SimpleNamespace(close_request=lambda _s: None), s))):
            with self.subTest(name):
                ours, theirs = socket.socketpair()
                self.addCleanup(theirs.close)
                s = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).wrap_socket(ours, server_side=True, do_handshake_on_connect=False)
                self.addCleanup(s.close)
                theirs.settimeout(3)
                if name == "answered":        # it waits for the caller's end
                    theirs.shutdown(socket.SHUT_WR)
                with mock.patch.object(ssl.SSLSocket, "shutdown", side_effect=AssertionError("it drops the TLS")):
                    end(s)
                while theirs.recv(100):       # a word of TLS may come first
                    pass


if __name__ == "__main__":
    unittest.main()
