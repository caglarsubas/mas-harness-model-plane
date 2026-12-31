"""The model file: its digest, and from its header the special tokens. Nothing behind the header is interpreted."""

import hashlib
import struct

_FORM = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_TEXT, _LIST, _TEMPLATE = 8, 9, "tokenizer.chat_template"
_CONTROL, _USER_DEFINED = 3, 4


class FileRefused(Exception):
    """The file is not one that this service can serve."""


def digest(path, stopped=lambda: False):
    """The file's sha256 in hex, or None if a stop came in between."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while piece := f.read(1 << 22):
            if stopped():
                return None
            h.update(piece)
    return h.hexdigest()


def special_tokens(path):
    """Text to number of each control token and each user-defined token of the file's own list."""
    try:
        with open(path, "rb") as f:
            entries = _entries(f)
        templates = [k for k in entries if k.startswith(_TEMPLATE)]
        names, kinds = entries["tokenizer.ggml.tokens"], entries["tokenizer.ggml.token_type"]
        special = {names[i].decode(): i for i, k in enumerate(kinds) if k in (_CONTROL, _USER_DEFINED)}
    except (KeyError, IndexError, TypeError, AttributeError, UnicodeDecodeError, struct.error) as x:
        raise FileRefused("header") from x
    if templates != [_TEMPLATE]:
        raise FileRefused("no chat template, or more than one")
    if entries.get("tokenizer.ggml.model") != b"gpt2":
        raise FileRefused("the tokenizer is no byte-level BPE")
    if len(names) != len(kinds) or not special or min(map(len, special)) < 2:
        raise FileRefused("the list of special tokens")
    return special


def _entries(f):
    def need(n):
        if n > 1 << 28:
            raise FileRefused("a length in the header")
        data = f.read(n)
        if len(data) != n:
            raise FileRefused("the header ends too early")
        return data

    def value(kind, depth=0):
        if kind == _TEXT:
            return need(struct.unpack("<Q", need(8))[0])
        if kind == _LIST:
            inner, n = struct.unpack("<IQ", need(12))
            if inner in _FORM:
                form = "<%d%s" % (n, _FORM[inner])
                return struct.unpack(form, need(struct.calcsize(form))) if n < 1 << 26 else need(1 << 29)
            if depth:
                raise FileRefused("a list in a list in the header")
            return [value(inner, depth + 1) for _ in range(n)]
        if kind not in _FORM:
            raise FileRefused("an unknown kind of value in the header")
        return struct.unpack("<" + _FORM[kind], need(struct.calcsize("<" + _FORM[kind])))[0]

    magic, version, _, count = struct.unpack("<4sIQQ", need(24))
    if magic != b"GGUF" or version not in (2, 3):
        raise FileRefused("not a model file of version 2 or 3")
    out = {}
    for _ in range(count):
        key = value(_TEXT).decode()
        if key in out:
            raise FileRefused("an entry of the header stands twice")
        out[key] = value(struct.unpack("<I", need(4))[0])
    return out
