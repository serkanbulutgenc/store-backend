"""Supplier HTML descriptions to the store's Description (Markdown).

Only what the Description supports is kept: paragraphs, line breaks, bold, italic,
headings, lists and http(s) or mailto links. Every other tag is dropped and its text
stays; scripts and styles go with their content. Text over the Description limit is cut
at a paragraph break (or at the limit when one paragraph is longer) and flagged.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser

from store_backend.services.catalog import DESCRIPTION_MAX

_DROP_WITH_CONTENT = {"script", "style", "head", "title"}
_BLOCKS = {"p", "div", "ul", "ol", "table", "tr", "section", "article"}
_BOLD = {"b", "strong"}
_ITALIC = {"i", "em"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_LINK_SCHEMES = ("http://", "https://", "mailto:")


@dataclass(frozen=True)
class Converted:
    text: str
    cut: bool = False


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.line = ""
        self.skip = 0
        self.lists: list[list[int]] = []  # [counter] per open list, 0 = bullets
        self.links: list[str | None] = []
        self.heading = 0

    def _flush(self) -> None:
        lines = (" ".join(line.split()) for line in self.line.split("\n"))
        text = "\n".join(line for line in lines if line)
        self.line = ""
        if text:
            self.blocks.append(text)

    def _text(self, piece: str) -> None:
        self.line += piece

    def handle_starttag(self, tag: str, attrs: list) -> None:  # noqa: C901, PLR0912
        if tag in _DROP_WITH_CONTENT:
            self.skip += 1
        elif self.skip:
            return
        elif tag in _BOLD:
            self._text("**")
        elif tag in _ITALIC:
            self._text("*")
        elif tag == "br":
            self.line += "\n"
        elif tag in _HEADINGS:
            self._flush()
            self.heading = int(tag[1])
        elif tag in ("ul", "ol"):
            self._flush()
            self.lists.append([0 if tag == "ul" else 1])
        elif tag == "li":
            self._flush()
            marker = "-"
            if self.lists and self.lists[-1][0]:
                marker = f"{self.lists[-1][0]}."
                self.lists[-1][0] += 1
            self.line = f"{marker} "
        elif tag in _BLOCKS:
            self._flush()
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self.links.append(href if href.lower().startswith(_LINK_SCHEMES) else None)
            if self.links[-1]:
                self._text("[")
        elif tag in ("td", "th"):
            self._text(" ")

    def handle_endtag(self, tag: str) -> None:  # noqa: C901
        if tag in _DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag in _BOLD:
            self._text("**")
        elif tag in _ITALIC:
            self._text("*")
        elif tag in _HEADINGS:
            self.line = "#" * self.heading + " " + self.line.strip()
            self.heading = 0
            self._flush()
        elif tag in ("ul", "ol"):
            self._flush()
            if self.lists:
                self.lists.pop()
        elif tag == "li" or tag in _BLOCKS:
            self._flush()
        elif tag == "a" and self.links:
            href = self.links.pop()
            if href:
                self._text(f"]({href})")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self._text(data)


def _join(blocks: list[str]) -> str:
    """Blocks joined by a blank line; list items sit on consecutive lines."""
    out = ""
    for block in blocks:
        item = block.startswith(("- ",)) or (block[:1].isdigit() and ". " in block[:4])
        if out:
            previous_item = out.rsplit("\n", 1)[-1].startswith("- ") or (
                out.rsplit("\n", 1)[-1][:1].isdigit()
            )
            out += "\n" if item and previous_item else "\n\n"
        out += block
    return out


def to_markdown(html: str) -> Converted:
    parser = _Converter()
    parser.feed(html or "")
    parser.close()
    parser._flush()  # noqa: SLF001
    text = _join(parser.blocks)
    if len(text) <= DESCRIPTION_MAX:
        return Converted(text)
    cut = text[:DESCRIPTION_MAX]
    paragraph_end = cut.rfind("\n\n")
    # Keep whole paragraphs when at least one fits; else cut the first one at the limit.
    return Converted(cut[:paragraph_end] if paragraph_end > 0 else cut, cut=True)
