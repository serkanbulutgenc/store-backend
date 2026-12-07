"""Looking up Google's product categories, by ID and by what the Owner types."""

from __future__ import annotations

import pytest

from store_backend.services import google_taxonomy as taxonomy

ELBISELER = 2271
ELBISELER_PATH = "Kıyafet ve Aksesuarlar > Giyim Eşyaları > Elbiseler"
TAKIM_ELBISELER = 1594
CANTALAR = 103
BAVULLAR_VE_CANTALAR = 5181


def test_a_known_id_gives_its_full_path():
    entry = taxonomy.get(ELBISELER)
    assert entry is not None
    assert (entry.id, entry.path) == (ELBISELER, ELBISELER_PATH)


def test_an_unknown_id_gives_nothing():
    assert taxonomy.get(999999) is None


@pytest.mark.parametrize(
    "typed",
    [
        "elbiseler",
        "ELBİSELER",  # a Turkish capital dotted I
        "Elbıseler",  # a dotless i
        "giyim esyalari elbiseler",  # no Turkish letters, several words
        "Eşyaları elbi",  # words in any order, each a part of the path
        "GİYİM EŞYALARI",  # capital Turkish letters
    ],
)
def test_typing_finds_the_category_ignoring_case_and_accents(typed):
    assert ELBISELER in {e.id for e in taxonomy.search(typed)}


def test_a_name_that_matches_the_last_part_comes_before_the_rest():
    found = taxonomy.search("elbiseler")
    assert found[0].id == ELBISELER
    assert TAKIM_ELBISELER in {e.id for e in found}


def test_a_name_that_is_exactly_the_last_part_comes_first_even_if_its_path_is_longer():
    # "Bavullar ve Çantalar" has the shorter path but only contains the word.
    found = taxonomy.search("cantalar")
    assert found[0].id == CANTALAR
    assert BAVULLAR_VE_CANTALAR in {e.id for e in found}


def test_every_typed_word_has_to_match():
    assert taxonomy.search("elbiseler zzzzqqqq") == []


def test_at_most_twenty_are_returned_and_nothing_for_blank_or_unmatched_text():
    assert len(taxonomy.search("a")) == taxonomy.MAX_RESULTS == 20  # noqa: PLR2004
    assert taxonomy.search("   ") == []
    assert taxonomy.search("zzzzqqqq") == []
