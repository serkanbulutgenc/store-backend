"""A Category's Google category: its own, or the nearest ancestor's."""

from __future__ import annotations

from http import HTTPStatus
from urllib.parse import urlencode

import pytest

from store_backend.services import catalog
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

BASE = "/api/admin"
KIYAFET = 166  # Kıyafet ve Aksesuarlar
ELBISELER = 2271  # Kıyafet ve Aksesuarlar > Giyim Eşyaları > Elbiseler
ELBISELER_PATH = "Kıyafet ve Aksesuarlar > Giyim Eşyaları > Elbiseler"


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def tree():
    giyim = catalog.create_category("Giyim")
    kadin = catalog.create_category("Kadın", parent=giyim)
    elbise = catalog.create_category("Elbise", parent=kadin)
    return {"giyim": giyim, "kadin": kadin, "elbise": elbise}


def patch(api, category, **body):
    return api.client.patch(
        f"{BASE}/categories/{category.pk}",
        body,
        content_type="application/json",
        headers=api.headers,
    )


def google(api, category):
    row = next(
        c for c in api.get(f"{BASE}/categories").json() if c["id"] == category.pk
    )
    return row["google_category"]


def search(api, text):
    return api.get(f"{BASE}/google-categories?{urlencode({'q': text})}")


def test_a_category_starts_without_one(staff_api, tree):
    assert google(staff_api, tree["giyim"]) is None


def test_a_chosen_category_shows_its_path_and_subcategories_inherit_it(
    staff_api,
    tree,
):
    response = patch(staff_api, tree["giyim"], google_category_id=KIYAFET)
    assert response.status_code == HTTPStatus.OK
    own = {"id": KIYAFET, "path": "Kıyafet ve Aksesuarlar", "inherited": False}
    assert response.json()["google_category"] == own
    assert google(staff_api, tree["giyim"]) == own
    for name in ("kadin", "elbise"):
        assert google(staff_api, tree[name]) == {**own, "inherited": True}


def test_a_subcategorys_own_choice_beats_the_ancestors_and_clearing_restores_it(
    staff_api,
    tree,
):
    patch(staff_api, tree["giyim"], google_category_id=KIYAFET)
    patch(staff_api, tree["elbise"], google_category_id=ELBISELER)
    assert google(staff_api, tree["elbise"]) == {
        "id": ELBISELER,
        "path": ELBISELER_PATH,
        "inherited": False,
    }
    assert google(staff_api, tree["kadin"])["id"] == KIYAFET

    patch(staff_api, tree["elbise"], google_category_id=None)
    assert google(staff_api, tree["elbise"])["id"] == KIYAFET
    assert google(staff_api, tree["elbise"])["inherited"] is True

    patch(staff_api, tree["giyim"], google_category_id=None)
    assert google(staff_api, tree["elbise"]) is None


def test_moving_a_category_changes_what_it_inherits(owner_api, tree):
    other = catalog.create_category("Ev")
    patch(owner_api, tree["giyim"], google_category_id=KIYAFET)
    assert google(owner_api, tree["kadin"])["id"] == KIYAFET
    moved = owner_api.post(
        f"{BASE}/categories/{tree['kadin'].pk}/move",
        {"parent_id": other.pk},
    )
    assert moved.status_code == HTTPStatus.OK
    assert google(owner_api, tree["kadin"]) is None
    assert google(owner_api, tree["elbise"]) is None


def test_an_unknown_google_category_is_refused_and_saving_other_properties_still_works(
    staff_api,
    tree,
):
    response = patch(staff_api, tree["giyim"], google_category_id=999999)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "google_category_id" in str(response.json())
    assert google(staff_api, tree["giyim"]) is None
    assert patch(staff_api, tree["giyim"], description="x").status_code == HTTPStatus.OK


def test_the_search_lists_matches_with_their_paths(staff_api):
    found = search(staff_api, "elbiseler").json()
    assert found[0] == {"id": ELBISELER, "path": ELBISELER_PATH}
    assert len(search(staff_api, "a").json()) == 20  # noqa: PLR2004
    assert search(staff_api, " ").json() == []
