"""Minimal S-expression reader for KiCad files. Returns nested lists; atoms are str (quoted strings
are returned as the Q subclass so "1" the pad name and 1 the number stay apart when it matters)."""
import re


class Q(str):
    """A quoted string atom."""


_TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def parse(text):
    stack, cur = [], []
    for m in _TOK.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            if not stack:
                raise ValueError("unbalanced parentheses")
            done = cur
            cur = stack.pop()
            cur.append(done)
        elif t[0] == '"':
            cur.append(Q(t[1:-1].replace('\\"', '"').replace("\\\\", "\\")))
        else:
            cur.append(t)
    if stack:
        raise ValueError("unbalanced parentheses")
    return cur[0]


def find(node, key):
    """First child list whose head is key, or None."""
    for c in node:
        if isinstance(c, list) and c and c[0] == key:
            return c
    return None


def findall(node, key):
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def val(node, key, default=None):
    c = find(node, key)
    return c[1] if c is not None and len(c) > 1 else default
