"""Google's product category list (Turkish), for choosing a Category's Google category.

The file is Google's published taxonomy, one `id - Top > Sub > Leaf` per line, kept as
downloaded. IDs are stable, so a Category stores only the number.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

MAX_RESULTS = 20
FILE = (
    Path(__file__).resolve().parent.parent
    / "catalog"
    / "data"
    / "google_product_taxonomy_tr-TR.txt"
)
SEPARATOR = " > "
# Typed without Turkish letters still finds them; case is dropped the Turkish way.
FOLD = str.maketrans("çğıİöşüÇĞÖŞÜ", "cgiiosucgosu")


@dataclass(frozen=True)
class Entry:
    id: int
    path: str
    leaf: str


def fold(text: str) -> str:
    return text.translate(FOLD).lower()


@cache
def _entries() -> tuple[tuple[Entry, str, str], ...]:
    """Every entry with its folded path and folded last part."""
    rows = []
    for line in FILE.read_text(encoding="utf-8").splitlines():
        ident, sep, path = line.partition(" - ")
        if not sep or not ident.isdigit():
            continue  # the version comment
        leaf = path.rsplit(SEPARATOR, 1)[-1]
        rows.append((Entry(int(ident), path, leaf), fold(path), fold(leaf)))
    return tuple(rows)


def get(ident: int) -> Entry | None:
    return next((e for e, _, _ in _entries() if e.id == ident), None)


def search(text: str, limit: int = MAX_RESULTS) -> list[Entry]:
    """Entries whose path holds every typed word; the last part matching comes first."""
    words = fold(text).split()
    if not words:
        return []
    whole = " ".join(words)
    hits = []
    for entry, path, leaf in _entries():
        if all(w in path for w in words):
            rank = 0 if leaf == whole else 1 if all(w in leaf for w in words) else 2
            hits.append((rank, len(entry.path), entry.id, entry))
    hits.sort(key=lambda h: h[:3])
    return [h[3] for h in hits[:limit]]
