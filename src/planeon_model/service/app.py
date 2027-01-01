"""The program: one port for calls and one for health, the engine as its child, first start, stop, health and one answer."""

import hmac
import http.client
import http.server
import json
import platform
import re
import select
import signal
import socket
import ssl
import threading
import time

from . import modelfile, owner, request
from .engine import HOST, AnswerRefused, Call, Ended, Engine, EngineFailed, NotOurs
from .lines import log
from .settings import SettingRefused
from .tokens import EngineAnswerRefused, TemplateRefused, TokenList

STOPPED, SETTING_REFUSED, LISTENER_REFUSED, LOOP_ENDED = 0, 64, 65, 66
OWN_LIMIT = 300.0           # seconds for one call; the caller's own time can only shorten it
HEAD_AND_BODY = 10.0        # seconds for a request to arrive
MOST_HEAD = 65536           # bytes of its first line and all its headers together; the library alone would hold a hundred lines of that size
FINISH = 13.0               # seconds that a running answer still has after a stop
CONNECTIONS = 64
PROOF_AFTER, PROOF_LIMIT = 60.0, 30.0
MOST_FAILED = 3             # proofs in a row, each with no other call beside it
_ID, _TIME = re.compile(r"[a-z][a-z0-9._-]{0,127}"), re.compile(r"[1-9][0-9]{0,5}")
_TYPES = {400: "invalid_request_error", 401: "authentication_error", 404: "not_found_error", 422: "invalid_request_error",
          429: "rate_limit_error", 500: "server_error", 503: "server_error", 504: "server_error"}


class PortRefused(Exception):
    pass


def family(host):
    return socket.AF_INET6 if ":" in host else socket.AF_INET


def free(port, host=HOST):
    """The port, or for 0 a free one. An OSError if somebody listens there; what is left of old connections is no hindrance."""
    with socket.socket(family(host)) as s:
        if port and s.connect_ex((host, port)) == 0:
            raise OSError("taken")
    with socket.socket(family(host)) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return s.getsockname()[1]


class Service:
    def __init__(self, settings):
        self.set, self.stopping, self.over = settings, threading.Event(), threading.Event()
        self.code, self.ready, self.engine, self.list = STOPPED, False, None, None
        self.places, self.calls, self.lock = threading.BoundedSemaphore(settings.answersAtOnce), {}, threading.Lock()
        self.proven, self.doubt = 0.0, threading.Event()

    # ------------------------------------------------------------ start, watch, stop
    def end(self, code, name, **more):
        """The first cause counts."""
        with self.lock:
            if self.over.is_set() or self.stopping.is_set():
                return
            self.code = code
            try:
                log(name, **more)
            finally:
                self.over.set()

    def run(self):
        """Runs until a stop or a cause of its own. Gives the exit code."""
        servers = []
        try:
            # Health is without TLS also on another address: it says two words, and who asks for them often cannot check a certificate.
            for name, handler, tls in (("healthPort", _Health, None), ("callPort", _Calls, self.set.tls)):
                try:
                    servers.append(_Server(self.set.listenAddress, getattr(self.set, name), handler, self, tls))
                except OSError:
                    raise PortRefused(name) from None
            if self.set.enginePort:
                self._engine_port()       # a mistake in the settings is told before the long look at the model
        except PortRefused as x:
            for s in servers:
                s.server_close()
            log("PORT_REFUSED", setting=str(x))
            return LISTENER_REFUSED
        for s in servers:
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        log("LISTENING", callsWithTls=self.set.tls is not None, thisMachineOnly=self.set.listenAddress == HOST)
        keeper = threading.Thread(target=self._keep, daemon=True)
        keeper.start()
        while not self.over.wait(0.1) and not self.stopping.is_set():
            pass
        self._finish(keeper)
        for s in reversed(servers):
            s.shutdown()
            s.server_close()
        return self.code

    def _engine_port(self):
        try:
            return free(self.set.enginePort)
        except OSError:
            raise PortRefused("enginePort") from None

    def _finish(self, keeper):
        self.stopping.set()
        self.ready = False
        end = time.monotonic() + FINISH
        while self.calls and self.code == STOPPED and time.monotonic() < end:
            time.sleep(0.05)
        with self.lock:
            left = list(self.calls.values())
        for call in left:
            call.stop("STOP")
        end = time.monotonic() + 2
        while self.calls and time.monotonic() < end:
            time.sleep(0.05)
        keeper.join(5)
        if self.engine:
            self.engine.stop()

    def _keep(self):
        try:
            if self._first_start():
                self._watch()
        except Exception as x:  # noqa: BLE001  whatever it was, the program must not go on without its watch
            self.end(LOOP_ENDED, "LOOP_ENDED", kind=type(x).__name__)

    def _halted(self):
        return self.stopping.is_set() or self.over.is_set()

    def _is_the_one(self, name, want):
        """The file's digest is the one of the settings; if not, that is the end. False also if a stop came in between."""
        try:
            got = modelfile.digest(getattr(self.set, name), self._halted)
        except OSError:
            got = ""
        if got not in (None, want):
            self.end(SETTING_REFUSED, "SETTING_FILE_REFUSED", setting=name)
        return got == want

    def _first_start(self):
        """The model takes long, so it comes first; the engine's file and the port are looked at directly before the start."""
        s = self.set
        if not self._is_the_one("modelFile", s.modelSha256):
            return False
        try:
            self.list = TokenList(modelfile.special_tokens(s.modelFile))
        except (OSError, modelfile.FileRefused):
            self.end(SETTING_REFUSED, "SETTING_FILE_REFUSED", setting="modelFile")
            return False
        if not self._is_the_one("engineFile", s.engineSha256):
            return False
        try:
            port = self._engine_port()
        except PortRefused as x:
            self.end(LISTENER_REFUSED, "PORT_REFUSED", setting=str(x))
            return False
        engine = Engine(s.engineFile, s.modelFile, port, s.contextTokens, s.answersAtOnce, s.threads)
        if self._halted():
            return False
        engine.start()
        self.engine = engine
        log("ENGINE_STARTED")
        return True

    def _watch(self):
        """Ready follows only from an answer, and ends only with a proof that failed. The engine's own health word says that the model is
        loaded, no more."""
        loaded, next_try, pause, failed = False, 0.0, 1.0, 0
        while not self._halted():
            if self.engine.ended():
                self.ready = False
                self.end(LOOP_ENDED, "ENGINE_ENDED")
                return
            now = time.monotonic()
            if not loaded:
                try:
                    with Call(5) as call:
                        loaded = bool(self.engine.loaded(call))
                except NotOurs as x:
                    self.end(LOOP_ENDED, str(x))
                    return
                except (EngineFailed, Ended):
                    pass
            due = not self.ready or self.doubt.is_set() or now - self.proven > PROOF_AFTER
            if not loaded or not due or (now < next_try and not self.doubt.is_set()):
                pass
            elif self.places.acquire(blocking=False):
                self.doubt.clear()
                alone, before = not self.calls, self.proven
                try:
                    good = self._proof()
                    if good and not self.ready and not self._halted():
                        log("READY", oneConnection=self.engine.one, portOwnerChecked=owner.KNOWN)
                    elif self.ready and not good and not self._halted():
                        log("NOT_READY")
                    self.ready = good and not self._halted()
                finally:
                    self.places.release()       # last: a call that waits for the place looks at ready first
                if good or self.proven != before:
                    failed = 0
                elif alone and not self.calls:          # beside a long answer a proof can be late without a fault
                    failed += 1
                if failed == MOST_FAILED:
                    self.end(LOOP_ENDED, "ENGINE_SILENT")      # whoever started the program starts it again, engine and all
                    return
                next_try = time.monotonic() + (0 if good else pause)
                pause = 1.0 if good else min(60.0, pause * 2)
            self.stopping.wait(0.1)

    def _proof(self):
        try:
            with Call(PROOF_LIMIT, gone=self._halted) as call:
                try:
                    self.engine.answer(call, self.list.chat(self.engine.post(call), [{"role": "user", "content": "ok"}]), 1, 0)
                except AnswerRefused:     # one token all the same
                    pass
            self._good()
            return True
        except NotOurs as x:
            self.end(LOOP_ENDED, str(x))
            return False
        except (EngineFailed, Ended, EngineAnswerRefused, TemplateRefused):
            return False

    def _proof_first(self):
        """Nothing was answered for long, or the engine has just failed a call: the next place is the proof's, so callers cannot keep it away for
        ever. An answer that is still being made is left alone: a long question takes the real engine more than a minute to read."""
        return (self.doubt.is_set() or time.monotonic() - self.proven > PROOF_AFTER) and not self.stopping.is_set()

    def _good(self):
        self.proven = time.monotonic()

    def not_ready(self):
        return "STOPPING" if self.stopping.is_set() else None if self.ready else "BACKEND_UNAVAILABLE"

    # ------------------------------------------------------------ one answer
    def answer(self, rid, seconds, begun, gone, body):
        """Gives status, body and further headers; raises request.Refused."""
        model, messages, tokens, heat = request.chat(request.parse(body))
        if model != self.set.modelName:
            raise request.Refused(404, "MODEL_NOT_FOUND")
        call, how, numbers, placed = Call(seconds, gone, begun), "FAILED", {}, False
        with self.lock:
            if rid in self.calls:
                raise request.Refused(422, "INVALID_REQUEST")
            if self.not_ready():
                raise request.Refused(503, "BACKEND_UNAVAILABLE")
            if len(self.calls) >= self.set.answersAtOnce:
                raise request.Refused(429, "QUEUE_FULL")
            self.calls[rid] = call
        try:
            with call:
                while not placed:                 # only the proof can hold the place; its end also says whether the engine is well
                    if self._proof_first():
                        time.sleep(0.05)
                    else:
                        placed = self.places.acquire(timeout=0.05)
                    call.check()
                    if self.not_ready() == "BACKEND_UNAVAILABLE":
                        raise EngineFailed()
                ids = self.list.chat(self.engine.post(call), messages)
                if len(ids) + tokens > self.set.contextTokens:
                    how = "REJECTED"
                    raise request.Refused(422, "INVALID_REQUEST")
                text, finish, wrote = self.engine.answer(call, ids, tokens, heat)
                call.check()
            self._good()
            how, numbers = "COMPLETED", {"tokensIn": len(ids), "tokensOut": wrote}
            return {"id": rid, "object": "chat.completion", "created": int(time.time()), "model": model,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}],
                    "usage": {"prompt_tokens": len(ids), "completion_tokens": wrote, "total_tokens": len(ids) + wrote}}
        except TemplateRefused:
            how = "REJECTED"
            raise request.Refused(422, "UNSUPPORTED_CAPABILITY") from None
        except AnswerRefused:
            self._good()
            how = "ANSWER_REFUSED"
            raise request.Refused(500, "INTERNAL_ERROR") from None
        except Ended as x:
            how = "TIMED_OUT" if str(x) == "DEADLINE" else "CANCELLED"
            raise request.Refused(*((504, "DEADLINE_EXCEEDED") if str(x) == "DEADLINE" else (503, "CANCELLED"))) from None
        except NotOurs as x:
            self.end(LOOP_ENDED, str(x))          # it got no text; a new start takes another port
            raise request.Refused(503, "BACKEND_UNAVAILABLE") from None
        except (EngineFailed, EngineAnswerRefused):
            self.doubt.set()              # the watch asks the engine itself; one caller's bad luck does not close the service
            raise request.Refused(503, "BACKEND_UNAVAILABLE") from None
        finally:
            with self.lock:
                self.calls.pop(rid, None)
            if placed:
                self.places.release()
            log("call", id=rid, end=how, ms=round((time.monotonic() - begun) * 1000), **numbers)


# ---------------------------------------------------------------- the two ports
def _shut(sock, how):
    """Shuts the socket itself. The shutdown of a TLS socket would first drop its TLS, and what another thread writes in that moment would go
    out in the clear."""
    try:
        socket.socket.shutdown(sock, how)
    except OSError:
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads, allow_reuse_address, request_queue_size = True, True, 64

    def __init__(self, host, port, handler, service, tls=None):
        self.service, self.slots, self.tls, self.address_family = service, threading.BoundedSemaphore(CONNECTIONS), tls, family(host)
        free(port, host)                  # reuse of an address must not hide that somebody listens there
        super().__init__((host, port), handler)

    def server_bind(self):                # without the base class's question to a name service
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()[:2]
        self.server_name, self.server_port = self.server_address

    def process_request(self, sock, address):
        if self.slots.acquire(blocking=False):
            try:
                super().process_request(sock, address)
            except Exception:             # no thread was to be had, and only the thread gives the slot back
                self.slots.release()
                raise
        else:
            self.shutdown_request(sock)

    def process_request_thread(self, sock, address):
        try:
            if self.tls:                  # here and not where connections are taken: a slow one must not hold up the others
                try:
                    sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
                except (OSError, ValueError):       # it has left already
                    self.shutdown_request(sock)
                    return
            super().process_request_thread(sock, address)
        finally:
            self.slots.release()

    def shutdown_request(self, sock):
        _shut(sock, socket.SHUT_WR)
        self.close_request(sock)

    def handle_error(self, _sock, _address):
        """A caller who left, or one whose time to send was over. Nothing of it is written."""


class _Head:
    """What a caller sends, counted while the library reads the head line by line. The body has its own limit, after the key."""

    def __init__(self, f):
        self.f, self.left, self.read, self.close = f, MOST_HEAD, f.read, f.close

    def readline(self, most):
        line = self.f.readline(min(most, self.left + 1))
        self.left -= len(line)
        if self.left < 0:
            raise http.client.LineTooLong("head")
        return line


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = OWN_LIMIT + 60

    def setup(self):
        super().setup()
        self.rfile = _Head(self.rfile)
        self.arrival = threading.Timer(HEAD_AND_BODY, self._too_slow)
        self.arrival.daemon = True
        self.arrival.start()
        if self.server.tls:
            try:
                self.connection.do_handshake()      # within the time for the request
            except BaseException:
                self.arrival.cancel()
                raise

    def _too_slow(self):
        _shut(self.connection, socket.SHUT_RDWR)

    def finish(self):
        self.arrival.cancel()
        super().finish()

    def handle(self):                     # one request for each connection
        self.close_connection = True
        try:
            self.handle_one_request()
        except http.client.LineTooLong:   # in the first line; the library itself sees to the headers
            self.requestline = self.request_version = self.command = ""
            self.give(431)

    def log_message(self, *_):
        pass

    def send_error(self, code, *_):       # the library's own refusals would repeat the request
        self.give(code)

    def give(self, status, value=None, **headers):
        data = b"" if value is None else json.dumps(value, ensure_ascii=False).encode()
        self.arrival.cancel()
        self.send_response_only(status)
        for k, v in {"Content-Length": str(len(data)), "Connection": "close", "Cache-Control": "no-store",
                     **({"Content-Type": "application/json"} if data else {}), **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.wfile.flush()
        self._drain()

    def _drain(self):
        """Closing with unread bytes would destroy the answer on its way; so they are thrown away, for 2 seconds at most."""
        end = time.monotonic() + 2
        try:
            if self.server.tls:
                self.connection.settimeout(2)
                try:
                    self.connection.unwrap()        # tells the caller that nothing was cut off
                except (OSError, ValueError):
                    pass
            _shut(self.connection, socket.SHUT_WR)
            while (left := end - time.monotonic()) > 0:
                self.connection.settimeout(left)
                if not socket.socket.recv(self.connection, 65536):
                    return
        except OSError:
            pass


class _Health(_Handler):
    def do_GET(self):
        if self.path == "/health/live":
            return self.give(200, {"status": "alive"})
        if self.path == "/health/ready":
            why = self.server.service.not_ready()
            return self.give(503, {"status": "not_ready", "reasonCode": why}) if why else self.give(200, {"status": "ready"})
        self.give(404)

    do_HEAD = do_GET

    def do_POST(self):
        self.give(405 if self.path in ("/health/live", "/health/ready") else 404)

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_POST


class _Calls(_Handler):
    def refuse(self, status, code):
        more = {"Retry-After": "5"} if status == 429 else {}
        self.give(status, {"error": {"code": code, "type": "cancelled_error" if code == "CANCELLED" else _TYPES[status],
                                     "message": "The request could not be completed.", "param": None}}, **more)

    def known(self):
        keys = self.headers.get_all("Planeon-Workload-Token", [])
        given = keys[0].encode("latin-1", "replace") if len(keys) == 1 else b""
        return hmac.compare_digest(given, self.server.service.set.callerKey) and "Authorization" not in self.headers

    def do_GET(self):
        if not self.known():
            return self.refuse(401, "UNAUTHENTICATED")
        self.give(405 if self.path == "/v1/chat/completions" else 404)

    do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_GET

    def do_POST(self):
        begun = time.monotonic()
        if not self.known():
            return self.refuse(401, "UNAUTHENTICATED")
        if self.path != "/v1/chat/completions":
            return self.give(404)
        try:
            seconds, rid = self._time(), self._id()
            answer = self.server.service.answer(rid, seconds, begun, self._gone, self._body())
        except request.Refused as x:
            return self.refuse(*x.args)
        except Exception as x:  # noqa: BLE001  a fault of our own is a 500 without a text
            log("INTERNAL_ERROR", kind=type(x).__name__)
            return self.refuse(500, "INTERNAL_ERROR")
        self.give(200, answer)

    def _time(self):
        given = self.headers.get_all("Planeon-Time-Left-Ms", [])
        if not given:
            return OWN_LIMIT
        if len(given) > 1 or not _TIME.fullmatch(given[0].strip(" \t")) or int(given[0]) > 600000:
            raise request.Refused(400, "INVALID_REQUEST")
        return min(OWN_LIMIT, int(given[0]) / 1000)

    def _id(self):
        given = self.headers.get_all("Planeon-Request-Id", [])
        if len(given) != 1 or not _ID.fullmatch(given[0]) or any(h in self.headers for h in ("X-Harness-Admission", "X-Harness-Binding")):
            raise request.Refused(422, "INVALID_REQUEST")
        return given[0]

    def _body(self):
        size = self.headers.get_all("Content-Length", [])
        if len(size) != 1 or not re.fullmatch(r"[0-9]{1,8}", size[0]) or "Transfer-Encoding" in self.headers or int(size[0]) > request.MOST_BYTES:
            raise request.Refused(422, "INVALID_REQUEST")
        try:
            data = self.rfile.read(int(size[0]))
        except OSError:
            data = b""
        if len(data) != int(size[0]):         # the sender left or was too slow
            raise request.Refused(400, "INVALID_REQUEST")
        self.arrival.cancel()
        return data

    def _gone(self):
        """The caller has closed its side. Bytes behind the body are thrown away, else they would hide that. With TLS they are taken
        as they come, undeciphered: the caller's word of farewell is among them, and nothing more is read from this connection."""
        try:
            for _ in range(16):
                if not select.select([self.connection], [], [], 0)[0]:
                    return False
                if not socket.socket.recv(self.connection, 65536):
                    return True
            return False
        except (OSError, ValueError):
            return True


def main(folder):
    from .settings import read

    stop = threading.Event()
    service = None

    def on_signal(*_):
        stop.set()
        if service:
            service.stopping.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log("START", plane="model", program="model-service", python=platform.python_version(), openssl=ssl.OPENSSL_VERSION,
        callers="provisional: one key from a file", usageReceiver="NONE")
    try:
        service = Service(read(folder))
        if stop.is_set():
            service.stopping.set()
        code = service.run()
    except SettingRefused as x:
        log(x.args[0], setting=x.args[1])
        code = SETTING_REFUSED
    except Exception as x:  # noqa: BLE001  a fault of ours gets no traceback, for it could hold a path
        log("LOOP_ENDED", kind=type(x).__name__)
        code = LOOP_ENDED
    log({STOPPED: "STOPPED", SETTING_REFUSED: "SETTING_REFUSED", LISTENER_REFUSED: "LISTENER_REFUSED", LOOP_ENDED: "LOOP_ENDED"}[code], code=code)
    return code
