"""Markdown used by the campaign editor. Telegram and the panel share the same entities."""
from __future__ import annotations

import re
from typing import NamedTuple
from urllib.parse import urlsplit

_ESCAPE = r"\\([\\*~\x60[\]()])"
_TOKEN = re.compile(
    rf"(?P<escape>{_ESCAPE})|"
    r"(?P<link>\[(?P<label>(?:\\.|[^\]\\\n])+)\]\((?P<url>(?:\\[()]|[^()\s\\])+)\))|"
    r"(?P<code>(?<!\x60)\x60(?P<literal>[^\x60\n]+)\x60(?!\x60))|(?P<marker>\*+|~+)"
)
_FENCE = re.compile(r"^\x60{3}(?P<language>[\w+-]*)[ \t]*\n(?P<code>.*?)^\x60{3}[ \t]*(?=\n|$)", re.M | re.S)
_STYLE = {"*": "italic", "**": "bold", "~~": "strikethrough"}


class Mark(NamedTuple):
    kind: str
    attribute: str = ""


class Span(NamedTuple):
    mark: Mark
    children: list[str | Span]


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _url(value: str) -> str:
    value = re.sub(_ESCAPE, r"\1", value)
    if re.search(r"[\x00-\x20\x7f\\]", value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("https", "http") and parsed.hostname and parsed.username is None:
            return value
    except ValueError:
        pass
    return ""


def _inline(line: str) -> list[str | Span]:
    stack: list[tuple[str, list[str | Span]]] = [("", [])]
    end = 0
    for token in _TOKEN.finditer(line):
        stack[-1][1].append(line[end:token.start()])
        end = token.end()
        if token["escape"]:
            stack[-1][1].append(token[0][1:])
        elif token["link"]:
            if url := _url(token["url"]):
                stack[-1][1].append(Span(Mark("text_link", url), [re.sub(_ESCAPE, r"\1", token["label"])]))
            else:
                stack[-1][1].append(token[0])
        elif token["code"]:
            stack[-1][1].append(Span(Mark("code"), [token["literal"]]))
        else:
            marker = token[0]
            if len(marker) > 3 or marker.startswith("~") and marker != "~~":
                stack[-1][1].append(marker)
                continue
            if token.start() and not line[token.start() - 1].isspace():
                while len(stack) > 1 and marker.startswith(stack[-1][0]):
                    opened, contents = stack.pop()
                    stack[-1][1].append(Span(Mark(_STYLE[opened]), contents))
                    marker = marker[len(opened):]
            if end < len(line) and not line[end].isspace() and len(stack) < 16:
                if marker == "***":
                    stack.append(("**", []))
                    marker = "*"
                if marker:
                    stack.append((marker, []))
            else:
                stack[-1][1].append(marker)
    stack[-1][1].append(line[end:])
    while len(stack) > 1:
        opened, contents = stack.pop()
        stack[-1][1].extend([opened, *contents])
    return stack[0][1]


def _blocks(source: str):
    def lines(text):
        for line in text.splitlines(keepends=True):
            line = re.sub(r"^[-+] ", "• ", line)
            heading = re.match(r"^#{1,6}[ \t]+(.+)$", line)
            if heading:
                yield Span(Mark("bold"), _inline(heading[1]))
                yield line[heading.end():]
            else:
                yield from _inline(line)

    end = 0
    for fence in _FENCE.finditer(source):
        yield from lines(source[end:fence.start()])
        code = fence["code"].removesuffix("\n")
        yield Span(Mark("pre", fence["language"]), [code])
        end = fence.end()
    yield from lines(source[end:])


def render(source: str, mode: str) -> tuple[str, list[dict]]:
    if mode == "plain":
        return source, []
    runs: list[tuple[tuple[Mark, ...], list[str]]] = []

    def collect(nodes, active: tuple[Mark, ...] = ()):
        for node in nodes:
            if isinstance(node, Span):
                mark = node.mark
                # Telegram code blocks and inline code cannot overlap other entities.
                marks = (mark,) if mark.kind in ("pre", "code") else active + (mark,)
                collect(node.children, tuple(dict.fromkeys(marks)))
            elif node:
                if not runs or runs[-1][0] != active:
                    runs.append((active, []))
                runs[-1][1].append(node)

    collect(_blocks(source))
    text, entities = [], []
    offset = 0
    for marks, parts in runs:
        value = "".join(parts)
        length = units(value)
        text.append(value)
        for kind, attribute in marks:
            entity = {"type": kind, "offset": offset, "length": length}
            if attribute:
                entity["url" if kind == "text_link" else "language"] = attribute
            entities.append(entity)
        offset += length
    return "".join(text), entities
