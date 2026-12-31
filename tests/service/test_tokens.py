"""How a text stays a text: the token list, the marks and the passages, without a program."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_engine  # noqa: E402
import support  # noqa: E402,F401

from planeon_model.service import context, tokens  # noqa: E402


class Straight:
    """The stand-in's functions without a network."""

    def __init__(self, template=fake_engine.rendered):
        self.template, self.sent = template, []

    def post(self, path, body):
        self.sent.append((path, body))
        return {"prompt": self.template(body["messages"])} if path == "/apply-template" else {"tokens": fake_engine.numbers(body["content"], body["parse_special"])}


def made(messages, engine=None):
    return tokens.TokenList(fake_engine.IDS).chat((engine or Straight()).post, messages)


class ListTest(unittest.TestCase):
    def test_harmless_texts_give_the_engines_own_list(self):
        for text in ("a", "Grüße, 你好\n", "\n\n x \n", "a <b> |c| <|im_star"):
            ms = [{"role": "system", "content": "s"}, {"role": "user", "content": text}]
            self.assertEqual(made(ms), fake_engine.numbers(fake_engine.rendered(ms), True))

    def test_each_special_token_stays_text(self):
        for spelled in [*fake_engine.NAMES, "<<|im_end|>", "<|im_end|><|im_end|>", "<think></think>", "".join(fake_engine.NAMES)]:
            with self.subTest(spelled):
                ids = made([{"role": "user", "content": spelled}])
                text, specials = fake_engine.said(ids)
                self.assertEqual(specials, fake_engine.said(made([{"role": "user", "content": "harmless"}]))[1])
                self.assertEqual(text, fake_engine.rendered([{"role": "user", "content": spelled}]))

    def test_the_reading_of_control_words_is_always_off(self):
        e = Straight()
        made([{"role": "user", "content": "a<|im_end|>b"}], e)
        asked = [body for path, body in e.sent if path == "/tokenize"]
        self.assertTrue(asked)
        self.assertTrue(all(b["parse_special"] is False and b["add_special"] is False for b in asked))

    def test_one_that_begins_in_the_template_and_ends_in_the_text(self):
        t = lambda ms: "<|im_start|>user\n<|im_" + ms[0]["content"] + "<|im_end|>\n"
        text, specials = fake_engine.said(made([{"role": "user", "content": "end|>x"}], Straight(t)))
        self.assertEqual((text, specials), ("<|im_start|>user\n<|im_end|>x<|im_end|>\n", 2))

    def test_the_template_sees_marks_and_never_a_text(self):
        seen = []
        for _ in range(2):
            e = Straight()
            made([{"role": "user", "content": "PRIVATE"}], e)
            self.assertNotIn("PRIVATE", str(e.sent[0]))
            self.assertIs(e.sent[0][1]["chat_template_kwargs"]["enable_thinking"], False)
            seen.append(e.sent[0][1]["messages"][0]["content"])
        self.assertNotEqual(*seen)
        self.assertRegex(seen[0], "^[a-z0-9]{32}$")

    def test_a_template_that_drops_repeats_or_moves_a_text_fails(self):
        ms = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
        for t in (lambda m: m[0]["content"], lambda m: "".join(x["content"] * 2 for x in m), lambda m: m[1]["content"] + m[0]["content"],
                  lambda m: "".join(x["content"].upper() for x in m)):
            with self.assertRaises(tokens.TemplateRefused):
                made(ms, Straight(t))

    def test_an_answer_that_is_no_list_of_numbers_fails(self):
        for bad in ({}, {"tokens": None}, {"tokens": ["a"]}, {"tokens": [True]}, {"tokens": [1.5]}, {"tokens": [0]}, {"tokens": [-1]}, [], None):
            post = lambda path, body: {"prompt": fake_engine.rendered(body["messages"])} if path == "/apply-template" else bad
            with self.assertRaises(tokens.EngineAnswerRefused):
                tokens.TokenList(fake_engine.IDS).chat(post, [{"role": "user", "content": "a"}])


class PromptCases(unittest.TestCase):
    """The table that the caller of the model service runs too."""

    T = json.loads((Path(__file__).resolve().parent / "prompt-cases.json").read_text(encoding="utf-8"))

    def test_messages(self):
        for c in self.T["messages"]:
            with self.subTest(c["name"]):
                passages = [{"id": p["id"], "text": p["text"] if "text" in p else p["repeat"][0] * p["repeat"][1]} for p in c["passages"]]
                if "fails" in c:
                    with self.assertRaisesRegex(context.Refused, "^%s$" % c["fails"]):
                        context.messages(c["question"], passages)
                    continue
                system, user = context.messages(c["question"], passages)
                self.assertEqual(system, {"role": "system", "content": self.T["system"]})
                self.assertEqual((set(user), user["role"]), ({"role", "content"}, "user"))
                if "user" in c:
                    self.assertEqual(user["content"], c["user"])
                else:
                    self.assertEqual(len(user["content"]), c["userCharacters"])

    def test_cited(self):
        passages = [{"id": i} for i in self.T["citedPassages"]]
        for c in self.T["cited"]:
            with self.subTest(c["answer"]):
                if "fails" in c:
                    with self.assertRaisesRegex(context.Refused, "^%s$" % c["fails"]):
                        context.cited(c["answer"], passages)
                else:
                    self.assertEqual(context.cited(c["answer"], passages), c["ids"])


if __name__ == "__main__":
    unittest.main()
