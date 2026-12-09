# ruff: noqa: F811
"""Renamed Collections and Campaign pages keep their old addresses (store-infra#298).

The Store API answers an old address with the page at its current slug; the Storefront
turns the difference into a 301."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from itertools import count

import pytest
from django.test import Client
from django.utils import timezone

from store_backend.catalog.tests.test_collections_storefront import make_product
from store_backend.services import approval_queue
from store_backend.staff.tests.conftest import api_for  # noqa: F401
from store_backend.staff.tests.conftest import owner  # noqa: F401
from store_backend.staff.tests.conftest import staff_user  # noqa: F401

pytestmark = pytest.mark.django_db

COLLECTIONS = "/api/admin/collections"
numbers = count()


@pytest.fixture
def boss(owner, api_for):
    return api_for(owner, enrol=True)


@pytest.fixture
def staff(staff_user, api_for):
    return api_for(staff_user)


def collection(client, name="Yaz", *, publish=True):
    product = make_product(f"{name} elbisesi {next(numbers)}")
    response = client.post(COLLECTIONS, {"name": name, "product_ids": [product.pk]})
    assert response.status_code == HTTPStatus.CREATED, response.content
    made = response.json()
    if publish:
        published = client.post(f"{COLLECTIONS}/{made['id']}/publish")
        assert published.status_code == HTTPStatus.OK, published.content
    return made


def rename(client, made, slug):
    return client.patch(f"{COLLECTIONS}/{made['id']}", {"slug": slug})


def shown(slug):
    return Client().get(f"/api/store/collections/{slug}")


def test_an_old_collection_address_answers_with_the_current_one(boss):
    made = collection(boss)

    assert rename(boss, made, "sonbahar").status_code == HTTPStatus.OK

    assert shown("yaz").json()["slug"] == "sonbahar"


def test_every_earlier_address_leads_straight_to_the_latest(boss):
    made = collection(boss)

    rename(boss, made, "sonbahar")
    rename(boss, made, "kis")

    assert shown("yaz").json()["slug"] == "kis"
    assert shown("sonbahar").json()["slug"] == "kis"


def test_a_collection_may_take_back_its_own_old_address(boss):
    made = collection(boss)
    rename(boss, made, "sonbahar")

    assert rename(boss, made, "yaz").status_code == HTTPStatus.OK

    assert shown("yaz").json()["slug"] == "yaz"
    assert shown("sonbahar").json()["slug"] == "yaz"
    rename(boss, made, "kis")
    assert shown("yaz").json()["slug"] == "kis"


def test_renaming_a_draft_that_was_never_published_reserves_nothing(boss):
    made = collection(boss, publish=False)
    rename(boss, made, "sonbahar")

    assert collection(boss)["slug"] == "yaz"


def test_another_collection_cannot_take_an_old_address(boss):
    made = collection(boss)
    rename(boss, made, "sonbahar")

    other = collection(boss, publish=False)  # same name: gets a numbered slug
    typed_new = boss.post(COLLECTIONS, {"name": "Başka", "slug": "yaz"})
    typed_later = rename(boss, other, "yaz")

    assert other["slug"] == "yaz-2"
    for refused in (typed_new, typed_later):
        assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, refused.content
        assert "slug" in refused.json()["fields"]
    assert shown("yaz").json()["slug"] == "sonbahar"


def test_a_staff_rename_redirects_once_the_owner_approves_it(boss, staff):
    made = collection(boss)

    assert rename(staff, made, "sonbahar").status_code == HTTPStatus.OK
    assert shown("sonbahar").status_code == HTTPStatus.NOT_FOUND
    assert boss.post(f"{COLLECTIONS}/{made['id']}/approve").status_code == HTTPStatus.OK

    assert shown("yaz").json()["slug"] == "sonbahar"


def test_an_old_address_of_an_unpublished_or_deleted_collection_is_not_found(boss):
    made = collection(boss)
    rename(boss, made, "sonbahar")

    boss.post(f"{COLLECTIONS}/{made['id']}/unpublish")
    assert shown("yaz").status_code == HTTPStatus.NOT_FOUND

    assert (
        boss.delete(f"{COLLECTIONS}/{made['id']}").status_code == HTTPStatus.NO_CONTENT
    )
    assert shown("yaz").status_code == HTTPStatus.NOT_FOUND
    assert collection(boss)["slug"] == "yaz"  # and the address is free again


# --- Campaign pages ------------------------------------------------------------------

PAGES = "/api/admin/campaign-pages"


def campaign_page(client, title="Bahar", *, publish=True, **fields):
    response = client.post(PAGES, {"title": title, **fields})
    assert response.status_code == HTTPStatus.CREATED, response.content
    made = response.json()
    if publish:
        published = client.post(f"{PAGES}/{made['id']}/publish")
        assert published.status_code == HTTPStatus.OK, published.content
    return made


def move(client, made, slug):
    return client.patch(f"{PAGES}/{made['id']}", {"slug": slug})


def visited(slug):
    return Client().get(f"/api/store/campaign-pages/{slug}")


def test_every_old_campaign_page_address_leads_to_the_latest(boss):
    made = campaign_page(boss)

    move(boss, made, "yaz")
    move(boss, made, "kis")

    assert visited("bahar").json()["slug"] == "kis"
    assert visited("yaz").json()["slug"] == "kis"


def test_a_staff_move_of_a_page_redirects_once_the_owner_approves_it(
    boss,
    staff,
    owner,
):
    made = campaign_page(boss)

    assert move(staff, made, "yaz").status_code == HTTPStatus.OK
    assert visited("yaz").status_code == HTTPStatus.NOT_FOUND
    approval_queue.approve(owner, "campaign_page", made["id"])

    assert visited("bahar").json()["slug"] == "yaz"


def test_another_campaign_page_cannot_take_an_old_address(boss):
    made = campaign_page(boss)
    move(boss, made, "yaz")

    other = campaign_page(boss, publish=False)  # same title: gets a numbered slug
    typed_new = boss.post(PAGES, {"title": "Başka", "slug": "bahar"})
    typed_later = move(boss, other, "bahar")

    assert other["slug"] == "bahar-2"
    for refused in (typed_new, typed_later):
        assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, refused.content
        assert "slug" in refused.json()["fields"]
    assert visited("bahar").json()["slug"] == "yaz"


def test_an_old_address_of_a_page_that_is_not_public_is_not_found(boss):
    made = campaign_page(boss)
    move(boss, made, "yaz")
    tomorrow = (timezone.now() + timedelta(days=1)).isoformat()

    boss.patch(f"{PAGES}/{made['id']}", {"starts_at": tomorrow})
    assert visited("bahar").status_code == HTTPStatus.NOT_FOUND

    boss.patch(f"{PAGES}/{made['id']}", {"starts_at": None})
    assert visited("bahar").status_code == HTTPStatus.OK
    boss.post(f"{PAGES}/{made['id']}/unpublish")
    assert visited("bahar").status_code == HTTPStatus.NOT_FOUND
