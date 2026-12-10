"""Render untrusted Markdown for Telegram and split it into balanced messages."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html import escape
from itertools import accumulate
from urllib.parse import urlsplit

from grapheme import graphemes  # type: ignore[import-untyped]
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

# Bound visible UTF-16 units and the Bot API's pre-parse UTF-8 bytes.
_MESSAGE_UNITS = 4096
_HTML_BYTES = 32768
_REPLY_BYTES = 48 * 1024
_REPLY_MESSAGES = 12
_TRUNCATED = "Response truncated at the Telegram delivery limit."
_CODE_START = "…\n"
_CODE_END = "\n…"
_MARKER_UNITS = len(_CODE_START) + len(_CODE_END)
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("strikethrough")

type Tag = tuple[str, str]
_BOLD = ("<b>", "</b>")
_QUOTE = ("<blockquote>", "</blockquote>")
_INLINE = {"strong": _BOLD, "em": ("<i>", "</i>"), "s": ("<s>", "</s>")}
# graphemeu does not ship type information.
_clusters: Callable[[str], Iterator[str]] = graphemes


@dataclass(frozen=True)
class Run:
    text: str
    tags: tuple[Tag, ...] = ()
    fenced: bool = False


@dataclass(frozen=True)
class TelegramChunk:
    html: str
    text: str


def _link_tag(href: object) -> Tag | None:
    if (
        not isinstance(href, str)
        or len(href) > 2048
        or any(char.isspace() or ord(char) < 32 or char == "\\" for char in href)
    ):
        return None
    try:
        url = urlsplit(href)
        if url.scheme not in ("http", "https") or not url.hostname or "@" in url.netloc:
            return None
    except ValueError:
        return None
    return (f'<a href="{escape(href, quote=True)}">', "</a>")


def _blocks(node: SyntaxTreeNode, tags: tuple[Tag, ...], depth: int) -> Iterator[Run]:
    for index, child in enumerate(node.children):
        if index:
            nested_list = node.type == "list_item" and child.type.endswith("_list")
            yield Run("\n" if nested_list else "\n\n", tags)
        yield from _runs(child, tags, depth)


def _runs(
    node: SyntaxTreeNode, tags: tuple[Tag, ...] = (), depth: int = 0
) -> Iterator[Run]:
    kind = node.type
    if kind in ("root", "list_item", "blockquote"):
        if kind == "blockquote" and _QUOTE not in tags:
            tags = (*tags, _QUOTE)
        yield from _blocks(node, tags, depth)
    elif kind in ("bullet_list", "ordered_list"):
        start = int(node.attrs.get("start", 1))
        for index, item in enumerate(node.children):
            marker = f"{start + index}." if kind == "ordered_list" else "•"
            yield Run(("\n" if index else "") + "  " * depth + marker + " ", tags)
            yield from _runs(item, tags, depth + 1)
    elif kind in ("text", "text_special", "html_inline", "html_block", "image"):
        yield Run(node.content, tags)
    elif kind in ("softbreak", "hardbreak", "hr"):
        yield Run("───" if kind == "hr" else "\n", tags)
    elif kind == "code_inline":
        # Telegram code entities cannot overlap with other entities.
        keep_label = _QUOTE in tags or any(
            opening.startswith("<a ") for opening, _ in tags
        )
        yield Run(node.content, tags if keep_label else (("<code>", "</code>"),))
    elif kind in ("fence", "code_block"):
        language = node.info.strip().split(maxsplit=1)
        opening = "<pre><code>"
        if language and re.fullmatch(r"[a-zA-Z0-9_+-]{1,32}", language[0]):
            opening = f'<pre><code class="language-{language[0]}">'
        yield Run(node.content, ((opening, "</code></pre>"),), fenced=True)
    else:
        tag = _INLINE.get(kind)
        if kind == "heading":
            tag = _BOLD
        elif kind == "link" and _QUOTE not in tags:
            tag = _link_tag(node.attrs.get("href"))
        for child in node.children:
            yield from _runs(
                child, (*tags, tag) if tag and tag not in tags else tags, depth
            )
        if (
            kind == "link"
            and _QUOTE in tags
            and _link_tag(href := node.attrs.get("href"))
        ):
            yield Run(f" ({href})", tags)


def _bounded_runs(source: Iterator[Run]) -> tuple[list[Run], bool]:
    """Bound retained text and tag bytes before expanding repeated link targets."""
    remaining = _REPLY_BYTES
    runs = []
    for run in source:
        if not run.text:
            continue
        tag_bytes = sum(len(part.encode()) for tag in run.tags for part in tag)
        encoded = run.text.encode()
        size = len(encoded) + tag_bytes
        if size > remaining:
            # Keep a prefix if a single large run crosses the budget.
            prefix = len(
                encoded[: max(0, remaining - tag_bytes)].decode(
                    "utf-8", errors="ignore"
                )
            )
            end = 0
            for cluster in _clusters(run.text):
                if end + len(cluster) > prefix:
                    break
                end += len(cluster)
            if end:
                runs.append(Run(run.text[:end], run.tags, run.fenced))
            return runs, True
        runs.append(run)
        remaining -= size
    return runs, False


def _boundary(
    text: str, boundaries: list[int], start: int, end: int, *, prefer_breaks: bool
) -> int:
    index = bisect_right(boundaries, end) - 1
    cap = boundaries[index]
    if cap <= start:
        # One oversized cluster cannot fit. Split at a Unicode code point.
        return end
    if prefer_breaks and end < len(text):
        floor = start + (cap - start) // 2
        nearby = boundaries[bisect_right(boundaries, floor) : index + 1]
        for separator in ("\n\n", "\n"):
            for stop in reversed(nearby):
                if text.endswith(separator, start, stop):
                    return stop
        for stop in reversed(nearby):
            if text[stop - 1].isspace():
                return stop
    return cap


def _encode_chunk(
    text: str, runs: list[Run], ends: list[int], start: int, end: int, max_bytes: int
) -> TelegramChunk | None:
    plain = text[start:end]
    index = bisect_right(ends, start)
    last = bisect_left(ends, end)
    blank = not plain.strip()
    if blank and not any(runs[i].fenced for i in range(index, last + 1)):
        return TelegramChunk("", "")

    # Telegram trims edge whitespace and rejects whitespace-only messages.
    # Place visible separators outside the code entity, preserving its payload.
    leading = len(plain) - len(plain.lstrip())
    trailing = len(plain) - len(plain.rstrip())
    prefix = (
        _CODE_START
        if leading
        and any(
            runs[i].fenced for i in range(index, bisect_left(ends, start + leading) + 1)
        )
        else ""
    )
    suffix = (
        _CODE_END
        if trailing
        and any(
            runs[i].fenced for i in range(bisect_right(ends, end - trailing), last + 1)
        )
        else ""
    )
    pieces = [prefix]
    remaining = max_bytes - len((prefix + suffix).encode())
    active: tuple[Tag, ...] = ()
    while start < end:
        run = runs[index]
        common = 0
        for previous, current in zip(active, run.tags, strict=False):
            if previous != current:
                break
            common += 1
        stop = min(end, ends[index])
        offset = ends[index] - len(run.text)
        literal = run.text[start - offset : stop - offset]
        tags = (
            *(closing for _, closing in reversed(active[common:])),
            *(opening for opening, _ in run.tags[common:]),
        )
        remaining -= sum(len(tag.encode()) for tag in tags)
        remaining -= (
            len(literal.encode())
            + 4 * literal.count("&")
            + 3 * (literal.count("<") + literal.count(">"))
        )
        active = run.tags
        # Reserve enough room to close all currently open tags.
        if remaining < sum(len(closing) for _, closing in active):
            return None
        pieces.extend(tags)
        pieces.append(escape(literal, quote=False))
        start = stop
        index += 1
    pieces.extend(closing for _, closing in reversed(active))
    pieces.append(suffix)
    return TelegramChunk("".join(pieces), prefix + plain + suffix)


def render_reply(markdown: str) -> Iterator[TelegramChunk]:
    """Yield a bounded reply in delivery order, reserving room for a notice."""
    tree = SyntaxTreeNode(_MARKDOWN.parse(markdown))
    runs, truncated = _bounded_runs(_runs(tree))
    text = "".join(run.text for run in runs)
    fenced = any(run.fenced for run in runs)
    if not text.strip() and not fenced and not truncated:
        fallback = Run(
            markdown if markdown.strip() else "Pi completed without a text reply."
        )
        runs, truncated = _bounded_runs(iter((fallback,)))
        text = "".join(run.text for run in runs)
    ends = list(accumulate(len(run.text) for run in runs))
    boundaries = [0, *accumulate(len(cluster) for cluster in _clusters(text))]
    remaining = _REPLY_BYTES - len(_TRUNCATED.encode())
    available = _REPLY_MESSAGES - 1
    visible_limit = _MESSAGE_UNITS - (_MARKER_UNITS if fenced else 0)
    start = 0
    while start < len(text) and available and remaining > 0:
        end, units = start, 0
        while end < len(text):
            units += 2 if ord(text[end]) > 0xFFFF else 1
            if units > visible_limit:
                break
            end += 1
        end = _boundary(text, boundaries, start, end, prefer_breaks=True)
        chunk = None
        while start < end:
            chunk = _encode_chunk(
                text, runs, ends, start, end, min(remaining, _HTML_BYTES)
            )
            if chunk is not None:
                break
            middle = (start + end) // 2
            first_cluster = boundaries[bisect_right(boundaries, start)]
            # Try one complete cluster before splitting it for the HTML budget.
            end = (
                first_cluster
                if middle < first_cluster < end
                else _boundary(text, boundaries, start, middle, prefer_breaks=False)
            )
        if chunk is None:
            break
        start = end
        if chunk.text:
            available -= 1
            remaining -= len(chunk.html.encode())
            yield chunk
    if truncated or start < len(text):
        yield TelegramChunk(_TRUNCATED, _TRUNCATED)
