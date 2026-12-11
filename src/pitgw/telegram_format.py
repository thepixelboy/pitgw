"""Render untrusted Markdown for Telegram and split it into balanced messages."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html import escape
from ipaddress import IPv4Address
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
_REPLY_PHOTOS = 5
_CAPTION_UNITS = 1024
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
    photo: str | None = None


@dataclass(frozen=True)
class TelegramChunk:
    html: str
    text: str
    photo: str | None = None
    caption: str = ""

    def byte_size(self) -> int:
        markup_bytes = len(self.html.encode())
        if self.photo is None:
            return markup_bytes
        # Reserve enough bytes for either the photo or its text fallback.
        return max(
            len(self.photo.encode()) + len(self.caption.encode()),
            markup_bytes,
            len(self.text.encode()),
        )


def _anchor(href: str) -> Tag:
    return (f'<a href="{escape(href, quote=True)}">', "</a>")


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
    return _anchor(href)


def _image_url(src: object) -> str | None:
    if (
        not isinstance(src, str)
        or len(src) > 2048
        or re.search(r"[^a-zA-Z0-9._~:/?#\[\]@!$&'()*+,;=%-]|%(?![\da-fA-F]{2})", src)
    ):
        return None
    try:
        url = urlsplit(src)
        if (
            url.scheme != "https"
            or not re.fullmatch(
                r"(?:\[[\da-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]{1,5})?", url.netloc
            )
            or url.port == 0
            or url.hostname is None
        ):
            return None
        host = url.hostname.removesuffix(".")
        if not url.netloc.startswith("["):
            if host.replace(".", "").isdecimal():
                IPv4Address(host)
            elif len(host) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                return None
    except ValueError:
        return None
    return src


def _image_alt(node: SyntaxTreeNode) -> str:
    return "".join(
        " " if child.type in ("softbreak", "hardbreak") else child.content
        for child in node.walk(include_self=False)
        if child.type
        in ("text", "text_special", "code_inline", "softbreak", "hardbreak")
    ).strip()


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
    elif kind == "image":
        alt = _image_alt(node)
        src = _image_url(node.attrs.get("src"))
        yield Run(alt if src else alt or "Image", tags, photo=src)
    elif kind in ("text", "text_special", "html_inline", "html_block"):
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


def _caption(text: str) -> str:
    if len(text.encode("utf-16-le")) <= 2 * _CAPTION_UNITS:
        return text
    end = 0
    size = 0
    for cluster in _clusters(text):
        size += len(cluster.encode("utf-16-le")) // 2
        if size >= _CAPTION_UNITS:
            break
        end += len(cluster)
    return text[:end] + "…"


def _photo_runs(source: Iterator[Run]) -> Iterator[Run | TelegramChunk]:
    photos = 0
    for run in source:
        if run.photo is None:
            yield run
            continue
        link = _anchor(run.photo)
        enclosing_link = next(
            (tag for tag in run.tags if tag[0].startswith("<a ")), None
        )
        if photos < _REPLY_PHOTOS:
            alt = _caption(run.text)
            caption = escape(alt, quote=False)
            if enclosing_link:
                opening, closing = enclosing_link
                caption = f"{opening}{caption or 'Image'}{closing}"
            opening, closing = link
            yield TelegramChunk(
                f"{caption or 'Image'}\n{opening}Image source{closing}",
                f"{alt or 'Image'}\n{run.photo}",
                photo=run.photo,
                caption=caption,
            )
            photos += 1
        elif enclosing_link:
            yield Run(run.text or "Image", run.tags)
            yield Run(" (image source)", (link,))
        else:
            tags = tuple(tag for tag in run.tags if tag != _QUOTE)
            yield Run(run.text or "Image", (*tags, link))


def _bounded_runs(
    source: Iterator[Run | TelegramChunk],
) -> tuple[list[Run | TelegramChunk], bool]:
    """Bound retained text and tag bytes before expanding repeated link targets."""
    remaining = _REPLY_BYTES
    runs: list[Run | TelegramChunk] = []
    for run in source:
        if isinstance(run, TelegramChunk):
            size = run.byte_size()
            if size > remaining:
                return runs, True
            runs.append(run)
            remaining -= size
            continue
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


def _text_chunks(runs: list[Run], remaining: int) -> Iterator[TelegramChunk | None]:
    text = "".join(run.text for run in runs)
    fenced = any(run.fenced for run in runs)
    ends = list(accumulate(len(run.text) for run in runs))
    boundaries = [0, *accumulate(len(cluster) for cluster in _clusters(text))]
    visible_limit = _MESSAGE_UNITS - (_MARKER_UNITS if fenced else 0)
    start = 0
    while start < len(text) and remaining > 0:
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
            remaining -= len(chunk.html.encode())
            yield chunk
    if start < len(text):
        yield None


def _sections(
    runs: list[Run | TelegramChunk],
) -> Iterator[list[Run] | TelegramChunk]:
    text = []
    for run in runs:
        if isinstance(run, Run):
            text.append(run)
        else:
            if text:
                yield text
                text = []
            yield run
    if text:
        yield text


def render_reply(markdown: str) -> Iterator[TelegramChunk]:
    """Yield a bounded reply in delivery order, reserving room for a notice."""
    tree = SyntaxTreeNode(_MARKDOWN.parse(markdown))
    runs, truncated = _bounded_runs(_photo_runs(_runs(tree)))
    if not truncated and not any(
        isinstance(run, TelegramChunk) or run.text.strip() or run.fenced for run in runs
    ):
        fallback = Run(
            markdown if markdown.strip() else "Pi completed without a text reply."
        )
        runs, truncated = _bounded_runs(iter((fallback,)))
    remaining = _REPLY_BYTES - len(_TRUNCATED.encode())
    available = _REPLY_MESSAGES - 1
    for section in _sections(runs):
        chunks = (
            _text_chunks(section, remaining)
            if isinstance(section, list)
            else (section,)
        )
        for chunk in chunks:
            if chunk is None or not available:
                yield TelegramChunk(_TRUNCATED, _TRUNCATED)
                return
            size = chunk.byte_size()
            if size > remaining:
                yield TelegramChunk(_TRUNCATED, _TRUNCATED)
                return
            remaining -= size
            available -= 1
            yield chunk
    if truncated:
        yield TelegramChunk(_TRUNCATED, _TRUNCATED)
