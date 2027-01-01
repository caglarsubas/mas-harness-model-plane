"""From messages to the list of numbers that the engine gets. Text of a person or a document stays text.

The engine's own chat route joins template and messages and then reads control words anywhere in them, so a document could write a
system message. Here the template only ever sees a fresh mark in place of each text; the template's own special tokens become
numbers by the model file's list, and everything else goes to the engine's token route with the reading of control words off.
"""

import re
import secrets

_LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"


class TemplateRefused(Exception):
    """The template did not give each text back exactly once and in order."""


class EngineAnswerRefused(Exception):
    """The engine's answer has another form than it must have."""


class TokenList:
    def __init__(self, special):
        self.special, self.numbers = special, frozenset(special.values())
        self.find = re.compile("|".join(map(re.escape, sorted(special, key=len, reverse=True))))

    def chat(self, post, messages):
        """post(path, body) asks the engine and gives its JSON answer."""
        marked, marks = [], []
        for m in messages:
            mark = self._mark(messages)
            marks.append((mark, m["content"]))
            marked.append({"role": m["role"], "content": mark})
        got = post("/apply-template", {"messages": marked, "chat_template_kwargs": {"enable_thinking": False}})
        prompt = got.get("prompt") if isinstance(got, dict) else None
        if not isinstance(prompt, str):
            raise EngineAnswerRefused("template")
        ids, plain, wrote, at = [], "", 0, 0
        for mark, text in [*marks, (None, "")]:
            end = len(prompt) if mark is None else prompt.find(mark, at)
            if end < 0 or (mark and prompt.count(mark) != 1):
                raise TemplateRefused()
            part, done = prompt[at:end], 0
            for hit in self.find.finditer(part):
                ids += self._plain(post, plain + part[done:hit.start()])
                ids.append(self.special[hit.group()])
                plain, wrote, done = "", wrote + 1, hit.end()
            plain += part[done:] + text
            at = end + len(mark or "")
        ids += self._plain(post, plain)
        if sum(i in self.numbers for i in ids) != wrote:
            raise EngineAnswerRefused("a text became a special token")
        return ids

    def _mark(self, messages):
        while True:
            mark = "".join(secrets.choice(_LETTERS) for _ in range(32))
            if not any(mark in t for t in (*(m["content"] for m in messages), *self.special)):
                return mark

    def _plain(self, post, text):
        """Even with control words off, the engine reads user-defined tokens; so each spelling is divided after its first character."""
        out = []
        while hit := self.find.search(text):
            out += self._ask(post, text[:hit.start() + 1])
            text = text[hit.start() + 1:]
        return out + (self._ask(post, text) if text else [])

    @staticmethod
    def _ask(post, text):
        got = post("/tokenize", {"content": text, "add_special": False, "parse_special": False})
        ids = got.get("tokens") if isinstance(got, dict) else None
        if not isinstance(ids, list) or not ids or not all(type(i) is int and i >= 0 for i in ids):
            raise EngineAnswerRefused("tokens")
        return ids
