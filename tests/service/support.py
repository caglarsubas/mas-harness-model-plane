"""Lays out one whole installation in an empty folder and runs the program in it as an operator would."""

import hashlib
import http.client
import json
import os
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
for p in (str(SRC), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import fake_engine  # noqa: E402

KEY = "k" * 40
QUESTION = {"model": "qwen3-8b", "messages": [{"role": "user", "content": "How many days before?"}], "max_completion_tokens": 50, "temperature": 0}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def free_ports(n):
    socks = [socket.create_server(("127.0.0.1", 0)) for _ in range(n)]
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class Installation:
    def __init__(self, loading=0.0, **settings):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self.process = None
        self.lay_out(loading)
        self.health, self.calls, self.engine = free_ports(3)
        self.settings.update({"healthPort": self.health, "callPort": self.calls, "enginePort": self.engine, "contextTokens": 4096,
                              "answersAtOnce": 2, **settings})
        self.settings = {k: v for k, v in self.settings.items() if v is not None}

    def lay_out(self, loading=0.0):
        engine, model, key = self.dir / "llama-server", self.dir / "model.gguf", self.dir / "caller-key"
        engine.write_text("#!%s -IB\nimport sys\nsys.path.insert(0, %r)\nimport fake_engine\nfake_engine.main(%r, %r)\n"
                          % (sys.executable, str(HERE), str(self.dir), loading))
        engine.chmod(0o755)
        fake_engine.model_file(model)
        key.write_text(KEY + "\n")
        key.chmod(stat.S_IRUSR)
        self.mode("normal")
        self.settings = {"engineFile": "llama-server", "engineSha256": sha(engine), "modelFile": "model.gguf", "modelSha256": sha(model),
                         "modelName": "qwen3-8b", "callerKeyFile": "caller-key", "threads": 1}

    def with_tls(self):
        """An invented certificate for this machine, which is its own authority."""
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=made-up", "-addext",
                        "subjectAltName=IP:127.0.0.1,IP:::1", "-keyout", str(self.dir / "tls.key"), "-out", str(self.dir / "tls.crt")],
                       check=True, capture_output=True)
        (self.dir / "tls.key").chmod(0o400)
        self.settings.update({"tlsCertificateFile": "tls.crt", "tlsKeyFile": "tls.key"})
        self.context = ssl.create_default_context(cafile=str(self.dir / "tls.crt"))
        return self

    def host(self):
        return self.settings.get("listenAddress", "127.0.0.1")

    def way(self, port, timeout):
        if port == self.calls and "tlsKeyFile" in self.settings:
            return http.client.HTTPSConnection(self.host(), port, timeout=timeout, context=self.context)
        return http.client.HTTPConnection(self.host(), port, timeout=timeout)

    def mode(self, word):
        new = self.dir / "mode.new"
        new.write_text(word)
        new.replace(self.dir / "mode")

    def start(self, ready=True):
        (self.dir / "settings.json").write_text(json.dumps(self.settings))
        self.log = open(self.dir / "log", "wb")
        self.process = subprocess.Popen([sys.executable, "-B", "-m", "planeon_model.service"], stdout=self.log, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "PYTHONPATH": str(SRC),
                                                                       "PLANEON_SETTINGS_DIR": str(self.dir), "LLAMA_ARG_HOST": "0.0.0.0"})
        if ready:
            self.wait(lambda: self.get("/health/ready")[0] == 200)
        return self

    def wait(self, what, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if what():
                    return
            except OSError:
                pass
            time.sleep(0.03)
        raise AssertionError("did not happen in %s s; log:\n%s" % (seconds, self.logged()))

    def get(self, path, port=None, method="GET", headers=None):
        c = self.way(port or self.health, 10)
        try:
            c.request(method, path, headers=headers or {})
            r = c.getresponse()
            data = r.read()
            return r.status, json.loads(data) if data else None
        finally:
            c.close()

    def ask(self, body=QUESTION, key=KEY, rid="req-1", more=(), raw=None, path="/v1/chat/completions"):
        """One call. Gives status, body, headers."""
        c = self.way(self.calls, 30)
        try:
            data = raw if raw is not None else json.dumps(body).encode()
            c.putrequest("POST", path)
            for k, v in [("Content-Type", "application/json"), ("Content-Length", str(len(data))), ("Planeon-Workload-Token", key),
                         ("Planeon-Request-Id", rid), *more]:
                if v is not None:
                    c.putheader(k, v)
            c.endheaders(data)
            r = c.getresponse()
            data = r.read()
            return r.status, json.loads(data) if data else None, {k.lower(): v for k, v in r.getheaders()}
        finally:
            c.close()

    def recorded(self, path=None):
        f = self.dir / "record.jsonl"
        rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [r for r in rows if path is None or r["path"] == path]

    def starts(self):
        f = self.dir / "started.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def logged(self):
        return (self.dir / "log").read_text()

    def stop(self, sig=signal.SIGTERM, seconds=26):
        self.process.send_signal(sig)
        return self.process.wait(seconds)

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        for s in self.starts():       # a test that failed must leave nothing behind
            if alive(s["pid"]):
                os.kill(s["pid"], signal.SIGKILL)
        if self.process:
            self.log.close()
        self.tmp.cleanup()
