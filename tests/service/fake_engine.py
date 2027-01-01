"""A stand-in for the pinned engine, for tests only: it computes nothing and is no evidence about the real one.

It reads special tokens in a text where the real engine does: control and user-defined ones with the switch on, still the
user-defined ones with the switch off. Like the real one it takes a key from LLAMA_API_KEY and then asks for it everywhere
but at the routes in OPEN, read in the pinned source: tools/server/server-http.cpp, lines 338 to 345 (there also the files of its web page).
It ends a connection after 100 answers; that the real one's library does so too is assumed, not read.
What it was sent goes to record.jsonl in its folder; the file "mode" changes what it does.
"""

import http.server
import json
import os
import re
import struct
import sys
import time

NAMES = {"<|im_start|>": 3, "<|im_end|>": 3, "<think>": 4, "</think>": 4, "<tool_call>": 4}
OPEN = ("/", "/health", "/v1/health")
IDS = {n: i for i, n in enumerate(NAMES)}
BASE = len(NAMES)          # token BASE + b is the byte b
ANSWER = "Until 14 days before the crossing [1]."


def model_file(path, model=b"gpt2", kinds=None, template=b"fake template", extra=()):
    text = lambda b: struct.pack("<Q", len(b)) + b
    names = list(NAMES) + ["x%d" % i for i in range(256)]
    kinds = (kinds or list(NAMES.values())) + [1] * 256
    entries = [("general.name", 8, text(b"fake")), ("tokenizer.ggml.model", 8, text(model)),
               ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, len(names)) + b"".join(text(n.encode()) for n in names)),
               ("tokenizer.ggml.token_type", 9, struct.pack("<IQ%di" % len(kinds), 5, len(kinds), *kinds)), *extra]
    if template is not None:
        entries.append(("tokenizer.chat_template", 8, text(template)))
    with open(path, "wb") as f:
        f.write(struct.pack("<4sIQQ", b"GGUF", 3, 0, len(entries)))
        for k, t, v in entries:
            f.write(text(k.encode()) + struct.pack("<I", t) + v)


def rendered(messages):
    """The template; it knows no role "developer" and drops such a message in silence, as some real ones do."""
    out = "".join("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], m["content"]) for m in messages if m["role"] != "developer")
    return out + "<|im_start|>assistant\n<think>\n\n</think>\n\n"


def numbers(text, special):
    seen = [n for n, k in NAMES.items() if special or k == 4]
    out, pos = [], 0
    for m in re.finditer("|".join(map(re.escape, seen)), text):
        out += [BASE + b for b in text[pos:m.start()].encode()] + [IDS[m.group()]]
        pos = m.end()
    return out + [BASE + b for b in text[pos:].encode()]


def said(ids):
    """The text of a list, and how many special tokens it holds."""
    back = {i: n.encode() for n, i in IDS.items()}
    return b"".join(back[i] if i < BASE else bytes([i - BASE]) for i in ids).decode(), sum(i < BASE for i in ids)


def serve(folder, port, loading=0.0):
    ready_at = time.monotonic() + loading

    class Fake(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def note(self, **what):
            with open(os.path.join(folder, "record.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(what) + "\n")

        def begin(self, status=200):
            self.turns = getattr(self, "turns", 0) + 1
            self.send_response(status)
            if self.turns >= 100 or self.mode() == "hangs-up" or status == 401 and self.mode() == "hangs-up-after-401":
                self.send_header("Connection", "close")

        def mode(self):
            with open(os.path.join(folder, "mode"), encoding="utf-8") as f:
                return f.read().strip()

        def known(self):
            """The key is asked for before the route, as in the real one. What was not let in is noted as such."""
            key, mode = os.environ.get("LLAMA_API_KEY"), self.mode()
            if mode == "asks-no-key" or mode != "knows-no-key" and (key is None or self.headers["Authorization"] == "Bearer " + key):
                return True
            self.note(path="REFUSED", connection=self.client_address[1])
            self.give({"error": {"code": 401}}, 401)
            return False

        def give(self, value, status=200):
            data = json.dumps(value).encode()
            self.begin(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            up = time.monotonic() >= ready_at
            if self.path in OPEN:
                self.note(path=self.path, headers=sorted(k.lower() for k in self.headers))
            elif up and not self.known():       # while it loads, the real one says so before it asks for the key
                return None
            self.give({"status": "ok"} if up else {"error": {}}, 200 if up else 503)

        def do_POST(self):
            mode = self.mode()
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.known():
                return None
            self.note(path=self.path, body=body, connection=self.client_address[1], headers=sorted(k.lower() for k in self.headers))
            if self.path == "/apply-template":
                return self.give({"prompt": rendered(body["messages"])})
            if self.path == "/tokenize":
                return self.give({"tokens": numbers(body["content"], body["parse_special"])})
            if self.path != "/v1/completions" or not body["stream"]:
                return self.give({"error": {"message": "SECRET-ENGINE-TEXT"}}, 400)
            if mode == "refuses":
                return self.give({"error": {"message": "SECRET-ENGINE-TEXT"}}, 500)
            if mode == "exits":
                os._exit(7)
            self.stream(mode, body)

        def line(self, data):
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()

        def stream(self, mode, body):
            self.begin()
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            data = lambda v: self.line(b"data: " + json.dumps(v).encode() + b"\n\n")
            piece = lambda t, end=None: data({"choices": [{"index": 0, "text": t, "finish_reason": end}]})
            begun, end = time.monotonic(), "stop"
            first = re.search(r"\[1\]\n([^\n]+)", said(body["prompt"])[0]) if mode == "path" else None
            text = first.group(1) + " [1]" if first else {"thinks": "<think>hm</think>" + ANSWER, "empty": ""}.get(mode, ANSWER)
            words = re.findall(r"\S+\s*", text)
            if len(words) > body["max_tokens"]:
                words, end = words[:body["max_tokens"]], "length"
            try:
                if mode == "hangs":
                    time.sleep(60)
                if mode == "slow":
                    for _ in range(600):
                        piece("word ")
                        time.sleep(0.05)
                if mode == "signs":
                    self.line(b":\n\n")
                for word in words:
                    piece(word)
                    if mode == "signs":
                        self.line(b":\n\n")
                    if mode == "breaks":
                        return self.line(b"")
                    if mode == "error":
                        return data({"error": {"message": "SECRET-ENGINE-TEXT"}})
                piece("", "length" if mode == "length" else end)
                n = len(body["prompt"]) + (3 if mode == "miscounts" else 0)
                data({"choices": [], "usage": {"prompt_tokens": n, "completion_tokens": len(words), "total_tokens": n + len(words),
                                               "prompt_tokens_details": {"cached_tokens": 5 if mode == "reuses" else 0}}})
                if mode != "unmarked":
                    self.line(b"data: [DONE]\n\n")
                self.line(b"")
            except OSError:
                self.close_connection = True
                self.note(path="LEFT", after=round(time.monotonic() - begun, 2))

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads, request_queue_size = True, 64       # with fewer, a Mac turns connections away
        allow_reuse_port = sys.platform == "linux"          # so that a test can put a second listener on its port

    return Server(("127.0.0.1", port), Fake)


def main(folder, loading):
    port = int(sys.argv[sys.argv.index("--port") + 1])
    with open(os.path.join(folder, "started.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": sys.argv[1:], "env": sorted(os.environ), "pid": os.getpid()}) + "\n")
    serve(folder, port, loading).serve_forever()
