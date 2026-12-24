# SPDX-License-Identifier: ISC
"""Every frrtrace(N, provider, name, ...) must pass N arguments.

LTTng ignores N, but a USDT build expands to DTRACE_PROBE<N> and fails
to compile when the count is wrong.
"""

import os
import re

import pytest

topdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
CALL = re.compile(r"\bfrrtrace\s*\(")
# comments and string or character literals, which may hold commas
SKIP = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)


def mismatches(text):
    """[(line, declared, passed)] for each frrtrace() with a wrong count."""
    text = SKIP.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    bad = []
    for call in CALL.finditer(text):
        depth, commas, pos = 1, 0, call.end()
        while pos < len(text) and depth:
            char = text[pos]
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
            elif char == "," and depth == 1:
                commas += 1
            pos += 1
        declared = text[call.end() : pos].split(",")[0].strip()
        # the macro definition and an unterminated call are not call sites
        if depth or not declared.isdigit():
            continue
        if int(declared) != commas - 2:
            bad.append(
                (text.count("\n", 0, call.start()) + 1, int(declared), commas - 2)
            )
    return bad


# (kind, description, source, expected)
CASES = [
    ("pos", "count matches", "frrtrace(2, frr_bgp, ev, a, b);", []),
    ("pos", "call split over lines", "\nfrrtrace(3, p, n,\n\ta,\n\tb, c);", []),
    ("neg", "one argument too many", "frrtrace(2, p, n, a, b, c);", [(1, 2, 3)]),
    ("neg", "one argument too few", "\n\nfrrtrace(4, p, n, a, b, c);", [(3, 4, 3)]),
    ("bound", "no arguments", "frrtrace(0, p, n);", []),
    ("bound", "no arguments, one declared", "frrtrace(1, p, n);", [(1, 1, 0)]),
    ("corner", "commas inside a nested call", "frrtrace(2, p, n, f(a, b), c[1]);", []),
    (
        "corner",
        "comma in a string and a comment",
        'frrtrace(1, p, n, /* a, b */ "x,y");',
        [],
    ),
    (
        "corner",
        "macro definition is not a call",
        "#define frrtrace(nargs, p, n, ...) (void)0",
        [],
    ),
    (
        "corner",
        "two calls, second is wrong",
        "frrtrace(1, p, n, a);\nfrrtrace(1, p, n);",
        [(2, 1, 0)],
    ),
]


@pytest.mark.parametrize(
    "kind,description,source,expected", CASES, ids=["%s: %s" % c[:2] for c in CASES]
)
def test_mismatches(kind, description, source, expected):
    assert mismatches(source) == expected


def test_tree():
    bad = []
    for root, dirs, files in os.walk(topdir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if not name.endswith((".c", ".h")):
                continue
            path = os.path.join(root, name)
            with open(path, errors="replace") as source:
                for line, declared, passed in mismatches(source.read()):
                    bad.append(
                        "%s:%d: frrtrace(%d, ...) passes %d arguments"
                        % (os.path.relpath(path, topdir), line, declared, passed)
                    )
    assert not bad, "\n".join(bad)
