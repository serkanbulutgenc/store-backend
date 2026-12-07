"""The small rules of an XML import: HTML to Description, and the price rule."""

from __future__ import annotations

from decimal import Decimal

import pytest

from store_backend.services import import_html
from store_backend.services import import_sources
from store_backend.services.catalog import DESCRIPTION_MAX

# --- HTML to the store's Description (Markdown) ----------------------------------


@pytest.mark.parametrize(
    ("html", "markdown"),
    [
        ("<p>Hafif <b>kumaş</b></p>", "Hafif **kumaş**"),
        ("<p>Bir</p><p>İki <em>iki</em></p>", "Bir\n\nİki *iki*"),
        ("Satır<br/>sonu", "Satır\nsonu"),
        ("<ul><li>Pamuk</li><li>Keten</li></ul>", "- Pamuk\n- Keten"),
        ("<ol><li>Yıka</li><li>Ütüle</li></ol>", "1. Yıka\n2. Ütüle"),
        ("<h2>Bakım</h2><p>30 derece</p>", "## Bakım\n\n30 derece"),
        (
            '<a href="https://sup.example/x">detay</a>',
            "[detay](https://sup.example/x)",
        ),
        ("Tom &amp; Jerry &lt;3", "Tom & Jerry <3"),
    ],
)
def test_html_becomes_the_stores_markdown(html, markdown):
    assert import_html.to_markdown(html).text == markdown


@pytest.mark.parametrize(
    ("html", "markdown"),
    [
        ("<p>Güzel <span style='x'>elbise</span></p>", "Güzel elbise"),
        ("<script>alert(1)</script><p>Temiz</p>", "Temiz"),
        ("<style>p{}</style>Düz", "Düz"),
        ('<img src="https://sup.example/a.jpg">Yazı', "Yazı"),
        ('<a href="javascript:alert(1)">tıkla</a>', "tıkla"),
        ("<table><tr><td>A</td><td>B</td></tr></table>", "A B"),
    ],
)
def test_unsupported_tags_are_dropped_and_their_text_is_kept(html, markdown):
    assert import_html.to_markdown(html).text == markdown


def test_a_long_description_is_cut_at_a_paragraph_break_and_flagged():
    paragraph = "x" * 1900
    html = "".join(f"<p>{paragraph}</p>" for _ in range(3))
    result = import_html.to_markdown(html)
    assert result.cut is True
    assert result.text == f"{paragraph}\n\n{paragraph}"
    assert len(result.text) <= DESCRIPTION_MAX


def test_one_endless_paragraph_is_cut_at_the_limit():
    result = import_html.to_markdown("<p>" + "y" * 6000 + "</p>")
    assert result.cut is True
    assert len(result.text) == DESCRIPTION_MAX


def test_a_short_description_is_not_flagged():
    assert import_html.to_markdown("<p>Kısa</p>").cut is False


# --- the price rule of a source ---------------------------------------------------


@pytest.mark.parametrize(
    ("price", "markup", "step", "expected"),
    [
        ("199.90", None, 1, "199.90"),  # no markup: the file's price, as it is
        ("100", "1.5", 1, "150"),
        ("99.90", "1.35", 1, "135"),  # 134.865 to the nearest lira
        ("99.90", "1.35", 5, "135"),
        ("101", "1.2", 5, "120"),  # 121.2 to the nearest 5
        ("101", "1.2", 10, "120"),
        ("104", "1.2", 10, "120"),  # 124.8: the nearest 10 is 120
    ],
)
def test_the_price_follows_the_source_rule(price, markup, step, expected):
    got = import_sources.price_for(
        Decimal(price),
        Decimal(markup) if markup else None,
        step,
    )
    assert got == Decimal(expected)
