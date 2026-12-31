"""How a question and its passages become messages, and which passages an answer names.

The rule is the table tests/service/prompt-cases.json. The caller of the model service builds it for itself and runs the same
table; this module is the rule in Python, for the tests and the first real run.
"""

import re

SYSTEM = ("You answer questions of employees from the passages that you are given. Use nothing else. After each statement, name the "
          "passage that it comes from by its number in square brackets, for example [1]. Use square brackets for nothing else. "
          "If the passages do not hold the answer, say so and name no passage.")
MOST_PASSAGES, MOST_CHARACTERS = 5, 32768
_NAMED = re.compile(r"\[[ ]*([0-9]+(?:[ ]*,[ ]*[0-9]+)*)[ ]*\]")


class Refused(ValueError):
    """The table's word for why there is no result."""


def messages(question, passages):
    if not question:
        raise Refused("NO_QUESTION")
    if not passages:
        raise Refused("NO_PASSAGE")
    if len(passages) > MOST_PASSAGES:
        raise Refused("TOO_MANY_PASSAGES")
    if len({p["id"] for p in passages}) != len(passages):
        raise Refused("PASSAGE_TWICE")
    if not all(p["text"] for p in passages):
        raise Refused("EMPTY_PASSAGE")
    text = "Passages:\n\n" + "".join("[%d]\n%s\n\n" % (n, p["text"]) for n, p in enumerate(passages, 1)) + "Question: " + question
    if len(text) > MOST_CHARACTERS:
        raise Refused("TOO_LONG")
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]


def cited(answer, passages):
    """The ids that the answer names, in the order of their first mention. It says what the model named, not that it is right."""
    by_number, out = {str(n): p["id"] for n, p in enumerate(passages, 1)}, []
    for hit in _NAMED.finditer(answer):
        for number in hit.group(1).replace(" ", "").split(","):
            if number not in by_number:
                raise Refused("UNKNOWN_PASSAGE")
            if by_number[number] not in out:
                out.append(by_number[number])
    if not out:
        raise Refused("NO_SOURCE")
    return out
