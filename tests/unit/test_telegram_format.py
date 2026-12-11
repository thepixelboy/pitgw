"""Telegram markup safety and chunk boundaries."""

from html.parser import HTMLParser
from xml.etree import ElementTree

import pytest

from pitgw import telegram_format
from pitgw.telegram_format import TelegramChunk, render_reply


class VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def check(chunks: list[TelegramChunk]) -> None:
    for chunk in chunks:
        parser = VisibleText()
        parser.feed(chunk.html)
        parser.close()
        assert "".join(parser.parts) == chunk.text
        assert 0 < len(chunk.text.encode("utf-16-le")) // 2 <= 4096
        assert len(chunk.html.encode()) <= 32768
        ElementTree.fromstring(f"<root>{chunk.html}</root>")


def test_supported_markdown_uses_only_telegram_markup() -> None:
    source = (
        "# Heading\n\n"
        "A **bold and *italic*** word, ~~old~~ and `<cmd>`.\n\n"
        "> Quote **bold**\n>\n> > Nested\n\n"
        "3. First\n   - Nested list\n4. Second\n\n"
        "[**Site**](https://example.org/?a=1&b=2)\n\n"
        "```python\nprint('<word>')\n```"
    )
    chunks = list(render_reply(source))
    check(chunks)
    assert len(chunks) == 1
    assert chunks[0].html == (
        "<b>Heading</b>\n\n"
        "A <b>bold and <i>italic</i></b> word, <s>old</s> and "
        "<code>&lt;cmd&gt;</code>.\n\n"
        "<blockquote>Quote <b>bold</b>\n\nNested</blockquote>\n\n"
        "3. First\n  • Nested list\n4. Second\n\n"
        '<a href="https://example.org/?a=1&amp;b=2"><b>Site</b></a>\n\n'
        "<pre><code class=\"language-python\">print('&lt;word&gt;')\n</code></pre>\n…"
    )


def test_literal_html_and_unsupported_content_are_safe() -> None:
    chunks = list(
        render_reply(
            '<svg onload="bad()"> &lt;b&gt;\n\n'
            "![alt text](/pixel)\n\n"
            '```py"bad\n</pre><script>\n'
        )
    )
    check(chunks)
    [chunk] = chunks
    assert "&lt;svg" in chunk.html
    assert "&lt;b&gt;" in chunk.html
    assert "alt text" in chunk.html and "pixel" not in chunk.html
    assert "<pre><code>&lt;/pre&gt;&lt;script&gt;\n</code></pre>" in chunk.html


def test_images_split_surrounding_markup_and_keep_link_destinations() -> None:
    [before, image, after] = render_reply(
        "**before ![A *view* &amp; `detail`](https://example.org/view.jpg) after** "
        "[more](https://example.org/more)"
    )
    check([before, after])
    assert before.html == "<b>before </b>"
    assert after.html == '<b> after</b> <a href="https://example.org/more">more</a>'
    assert image.photo == "https://example.org/view.jpg"
    assert image.caption == "A view &amp; detail"

    [linked] = render_reply(
        "[![View](https://example.org/view.jpg)](https://example.org/full)"
    )
    assert linked.photo == image.photo
    assert linked.caption == '<a href="https://example.org/full">View</a>'
    assert '<a href="https://example.org/view.jpg">Image source</a>' in linked.html


@pytest.mark.parametrize(
    "target",
    [
        "http://example.org/p.png",
        "//example.org/p.png",
        "./relative.png",
        "file:///tmp/p.png",
        "data:image/png;base64,AAAA",
        "ftp://example.org/p.png",
        "https:///p.png",
        "https://user:pass@example.org/p.png",
        "https://user%40example.org/p.png",
        "https://example.org%2fother/p.png",
        "https://example.org\\other/p.png",
        "https://example..org/p.png",
        "https://example.org:65536/p.png",
        "https://example.org:/p.png",
        "https://[::1]other/p.png",
        "https://999.1.1.1/p.png",
        "https://example.org/" + "x" * 2048,
    ],
)
def test_unsupported_image_sources_are_never_sent_or_linked(target: str) -> None:
    [chunk] = render_reply(f"![label](<{target}>)")
    assert chunk.photo is None
    assert "<a " not in chunk.html
    assert "label" in chunk.text


def test_only_parsed_images_are_sent() -> None:
    [chunk] = render_reply(
        "`![code](https://example.org/code.png)` "
        '<img src="https://example.org/html.png">'
    )
    assert chunk.photo is None
    assert "&lt;img" in chunk.html


def test_empty_caption_and_grapheme_safe_caption_limit() -> None:
    [empty] = render_reply("![](https://example.org/view.jpg)")
    assert empty.photo is not None and empty.caption == ""
    assert empty.text == "Image\nhttps://example.org/view.jpg"

    prefix = "🙂" * 510
    [long] = render_reply(f"![{prefix}👩‍💻tail](https://example.org/view.jpg)")
    assert long.caption == prefix + "…"
    assert len(long.caption.encode("utf-16-le")) // 2 <= 1024
    [exact] = render_reply(f"![{'🙂' * 512}](https://example.org/view.jpg)")
    assert exact.caption == "🙂" * 512


def test_photo_limit_turns_extra_images_into_links() -> None:
    source = "\n\n".join(f"![view {i}](https://example.org/{i}.jpg)" for i in range(7))
    *photos, links = render_reply(source)
    assert [photo.photo for photo in photos] == [
        f"https://example.org/{i}.jpg" for i in range(5)
    ]
    assert links.photo is None
    assert '<a href="https://example.org/5.jpg">view 5</a>' in links.html
    assert '<a href="https://example.org/6.jpg">view 6</a>' in links.html


def test_photos_share_reply_message_and_byte_budgets() -> None:
    source = (
        "\n\n".join(
            f"{'x' * 1900}\n\n![view {i}](https://example.org/{i}.jpg)"
            for i in range(7)
        )
        + "&" * 14000
    )
    chunks = list(render_reply(source))
    assert len(chunks) == 12
    assert sum(chunk.photo is not None for chunk in chunks) == 5
    assert "truncated" in chunks[-1].text

    target = "https://example.org/view.jpg?" + "x&" * 950
    chunks = list(render_reply(f"![view](<{target}>)\n\n" + "&" * 12000))
    assert chunks[0].photo == target
    assert sum(chunk.byte_size() for chunk in chunks) <= 48 * 1024
    assert "truncated" in chunks[-1].text


@pytest.mark.parametrize(
    "target",
    [
        "javascript:alert(1)",
        "data:text/html,hi",
        "tg://user?id=42",
        "file:///etc/passwd",
        "//example.org",
        "/relative",
        "https://name:password@example.org/",
        "mailto:a@example.org",
        "javas&#99;ript:alert(1)",
    ],
)
def test_unsafe_href_is_never_emitted(target: str) -> None:
    chunks = list(render_reply(f"[label](<{target}>)"))
    check(chunks)
    [chunk] = chunks
    assert "<a " not in chunk.html
    assert "label" in chunk.text


def test_attribute_and_code_nesting_are_safe() -> None:
    chunks = list(
        render_reply(
            '[`link label`](<https://example.org/"evil">) and **left `code` right**\n\n'
            "> `quoted` [link](https://example.org/)\n"
        )
    )
    check(chunks)
    [chunk] = chunks
    root = ElementTree.fromstring(f"<root>{chunk.html}</root>")
    link = root.find("./a")
    assert link is not None and set(link.attrib) == {"href"}
    assert link.attrib["href"].startswith("https://example.org/")
    assert link.text == "link label"
    assert "<b>left </b><code>code</code><b> right</b>" in chunk.html
    assert "<blockquote>quoted link (https://example.org/)</blockquote>" in chunk.html


def test_malformed_markdown_and_empty_answers_remain_readable() -> None:
    chunks = list(render_reply("[broken **emphasis\n\n>"))
    check(chunks)
    assert "[broken **emphasis" in chunks[0].text
    assert list(render_reply(" \n\t"))[0].text == "Pi completed without a text reply."


@pytest.mark.parametrize(("length", "parts"), [(4095, 1), (4096, 1), (4097, 2)])
def test_exact_visible_limit_and_escaping(length: int, parts: int) -> None:
    chunks = list(render_reply("**" + "&" * length + "**"))
    check(chunks)
    assert len(chunks) == parts
    assert all(chunk.html.startswith("<b>") for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks) == "&" * length


@pytest.mark.parametrize(
    ("prefix", "cluster"),
    [
        ("x" * 4095, "🙂"),
        ("x" * 4094, "👩‍💻"),
        ("x" * 4095, "a\u0301"),
        ("x" * 4094, "🇪🇸"),
        ("x" * 4094, "क्ष"),
        ("x" * 4094, "각"),
    ],
)
def test_unicode_sequences_across_boundary(prefix: str, cluster: str) -> None:
    source = prefix + cluster + "終"
    chunks = list(render_reply(source))
    check(chunks)
    assert [chunk.text for chunk in chunks] == [prefix, cluster + "終"]


def _code_parts(chunks: list[TelegramChunk]) -> list[str]:
    return [
        code.text or ""
        for chunk in chunks
        for code in ElementTree.fromstring(f"<root>{chunk.html}</root>").iterfind(
            "./pre/code"
        )
    ]


def test_paragraph_and_long_code_split_with_balanced_markup() -> None:
    code = "x" * 3000 + "\n" + "<&🙂" * 2000 + "\n"
    source = "**" + "a" * 2500 + "**\n\n```js\n" + code + "```"
    chunks = list(render_reply(source))
    check(chunks)
    assert chunks[0].text == "a" * 2500 + "\n\n"
    assert all('<pre><code class="language-js">' in chunk.html for chunk in chunks[1:])
    parts = _code_parts(chunks)
    assert parts[0].endswith("\n")
    assert "".join(parts) == code


def test_oversized_grapheme_splits_without_losing_code_points() -> None:
    source = "a" + "\u0301" * 5000 + "終"
    chunks = list(render_reply(source))
    check(chunks)
    assert len(chunks) == 2
    assert "".join(chunk.text for chunk in chunks) == source


@pytest.mark.parametrize(
    "code",
    [
        "before\n" + " " * 9000 + "\nafter  \n\n",
        "  \t" * 2000 + "\n",
    ],
)
def test_fenced_whitespace_is_reconstructible_across_messages(code: str) -> None:
    chunks = list(render_reply("```text\n" + code + "```"))
    check(chunks)
    parts = _code_parts(chunks)
    assert len(parts) == len(chunks) > 1
    assert "".join(parts) == code
    # Code at the edges is protected against Telegram's message-level trimming.
    for chunk, part in zip(chunks, parts, strict=True):
        if part[0].isspace():
            assert chunk.html.startswith("…\n<pre>")
        if part[-1].isspace():
            assert chunk.html.endswith("</pre>\n…")


def test_large_encoded_links_split_before_preparse_byte_limit() -> None:
    href = "https://example.org/" + "a" * 1800
    chunks = list(render_reply(" ".join(f"[link]({href})" for _ in range(24))))
    check(chunks)
    assert len(chunks) > 1
    assert sum(chunk.html.count(f'href="{href}"') for chunk in chunks) == 24
    assert "".join(chunk.text for chunk in chunks) == " ".join(["link"] * 24)


def test_reference_link_amplification_is_bounded_during_rendering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = "[x] " * 7500 + "\n\n[x]: https://example.test/" + "a" * 2000
    assert len(source.encode()) < 32768
    link_count = 0
    original = telegram_format._link_tag

    def count_links(href: object) -> tuple[str, str] | None:
        nonlocal link_count
        link_count += 1
        return original(href)

    monkeypatch.setattr(telegram_format, "_link_tag", count_links)
    chunks = list(render_reply(source))
    check(chunks)
    assert 1 < len(chunks) <= 12
    assert sum(len(chunk.html.encode()) for chunk in chunks) <= 48 * 1024
    assert chunks[-1].text == "Response truncated at the Telegram delivery limit."
    assert link_count <= 26  # Stop before constructing thousands of long anchors.


def test_message_count_cap_reserves_a_truncation_notice() -> None:
    source = "\n\n".join(chr(97 + i) * 2100 for i in range(15))
    assert len(source.encode()) < 32768
    chunks = list(render_reply(source))
    check(chunks)
    assert len(chunks) == 12
    assert [chunk.text[0] for chunk in chunks[:-1]] == list("abcdefghijk")
    assert "truncated" in chunks[-1].text


def test_escaping_counts_toward_the_total_rendered_byte_budget() -> None:
    source = "&" * 25000
    chunks = list(render_reply(source))
    check(chunks)
    assert sum(len(chunk.html.encode()) for chunk in chunks) <= 48 * 1024
    assert 4096 < sum(len(chunk.text) for chunk in chunks[:-1]) < len(source)
    assert "truncated" in chunks[-1].text
