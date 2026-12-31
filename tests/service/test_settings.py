"""What the settings and a call's body must be, without a process or a port."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import KEY, QUESTION, Installation  # noqa: E402

from planeon_model.service import context, request, settings  # noqa: E402


class Settings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.i = Installation.__new__(Installation)       # its files alone, no ports
        self.i.dir = Path(tmp.name).resolve()
        self.i.lay_out()

    def why(self, **change):
        rows = {k: v for k, v in {**self.i.settings, **change}.items() if v is not None}
        (self.i.dir / "settings.json").write_text(json.dumps(rows))
        try:
            return settings.read(str(self.i.dir)) and None
        except settings.SettingRefused as x:
            return x.args[0]

    def test_the_least_that_is_needed(self):
        self.assertIsNone(self.why())
        out = settings.read(str(self.i.dir))
        self.assertEqual((out.listenAddress, out.callPort, out.healthPort, out.enginePort, out.answersAtOnce, out.tls),
                         ("127.0.0.1", 8468, 8469, 0, 1, None))
        self.assertEqual(out.callerKey, KEY.encode())

    def test_the_longest_question_has_room(self):
        self.why()
        rule, user = context.messages("\U00020000" * 2000, [{"id": str(n), "text": "a" * 2048} for n in range(context.MOST_PASSAGES)])
        texts, template, answer = len((rule["content"] + user["content"]).encode()), 35, 512
        self.assertLessEqual(texts + template + answer, settings.read(str(self.i.dir)).contextTokens, "a token is one byte at least")

    def test_what_is_refused(self):
        for change, word in (({"modelSha256": None}, "SETTING_MISSING"), ({"threads": "4"}, "SETTING_WRONG_TYPE"),
                             ({"threads": True}, "SETTING_WRONG_TYPE"), ({"answersAtOnce": 0}, "SETTING_OUT_OF_RANGE"),
                             ({"SECRET-NAME": 1}, "SETTING_UNKNOWN"), ({"modelSha256": "abc"}, "SETTING_OUT_OF_RANGE"),
                             ({"modelFile": "not-there"}, "SETTING_FILE_MISSING"), ({"listenAddress": "localhost"}, "SETTING_OUT_OF_RANGE"),
                             ({"tlsKeyFile": "caller-key"}, "SETTING_MISSING")):
            with self.subTest(change):
                self.assertEqual(self.why(**change), word)

    def test_no_other_address_without_a_certificate(self):
        for address in ("0.0.0.0", "::", "::1", "127.0.0.2", "192.0.2.1"):
            self.assertEqual(self.why(listenAddress=address), "SETTING_NEEDS_TLS", address)

    def test_a_key_that_others_can_read(self):
        for mode in (0o444, 0o404, 0o402, 0o401, 0o610, 0o620, 0o660):
            (self.i.dir / "caller-key").chmod(mode)
            self.assertEqual(self.why(), "SETTING_FILE_REFUSED", oct(mode))
        for mode in (0o400, 0o440, 0o600, 0o640):
            (self.i.dir / "caller-key").chmod(mode)
            self.assertIsNone(self.why(), oct(mode))


class Body(unittest.TestCase):
    def why(self, raw):
        try:
            return request.chat(request.parse(raw)) and None
        except request.Refused as x:
            return x.args

    def test_a_calls_body(self):
        q = lambda **k: json.dumps({**QUESTION, **k}).encode()
        self.assertIsNone(self.why(q()))
        for raw, why in ((b"{", (400, "MALFORMED_JSON")), (b'{"model":"a","model":"b"}', (400, "MALFORMED_JSON")), (b"[]", (422, "INVALID_REQUEST")),
                         (q(cache_prompt=True), (422, "INVALID_REQUEST")), (q(messages=[]), (422, "INVALID_REQUEST")),
                         (q(max_completion_tokens=True), (422, "INVALID_REQUEST")), (q(stream=True), (422, "UNSUPPORTED_CAPABILITY")),
                         (q(tools=[{}]), (422, "UNSUPPORTED_CAPABILITY"))):
            with self.subTest(raw):
                self.assertEqual(self.why(raw), why)


if __name__ == "__main__":
    unittest.main()
