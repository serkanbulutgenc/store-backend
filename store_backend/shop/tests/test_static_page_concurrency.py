"""Two Owners' requests meeting on Static pages.

Same approach as `test_checkout_concurrency`: real commits on separate connections,
all database work in short-lived threads, and everything they made deleted again. The
Audit log is switched off, since its rows could never be removed.
"""

from __future__ import annotations

import threading
import time

import pytest
from django.contrib.auth.models import Group
from django.db import transaction

from store_backend.api.errors import ConflictError
from store_backend.api.errors import UnprocessableError
from store_backend.services import audit
from store_backend.services import menu_admin
from store_backend.services import static_pages
from store_backend.shop.models import MenuItem
from store_backend.shop.models import StaticPage
from store_backend.shop.models import StaticPageSlug
from store_backend.shop.tests.test_checkout_concurrency import in_thread
from store_backend.users.models import User

pytestmark = pytest.mark.django_db

EMAIL = "yarisan@example.com"
# Long enough for the second request to reach the row the first one holds.
HOLD = 0.7


def _purge() -> None:
    MenuItem.objects.filter(menu__key="header").delete()
    mine = StaticPage.objects.filter(is_required=False)
    StaticPageSlug.objects.filter(page__in=mine.values("key")).delete()
    mine.delete()
    users = User.objects.filter(email=EMAIL)
    for user in users:
        user.groups.clear()
    # A raw delete: cascading would query the tables of other tests' throwaway models.
    users._raw_delete(users.db)  # noqa: SLF001


@pytest.fixture(autouse=True)
def _committed(monkeypatch):
    monkeypatch.setattr(audit, "record", lambda *args, **kwargs: None)
    in_thread(_purge)  # in case an earlier run died half way
    yield
    in_thread(_purge)


def _owner() -> int:
    user = User.objects.create(email=EMAIL, is_staff=True)
    user.groups.add(Group.objects.get(name="Owner"))
    return user.pk


def _page(owner_id: int) -> str:
    return static_pages.create(User.objects.get(pk=owner_id), title="Aynı").key


def _race(first, second) -> list:
    """Run `second` while `first` has done its work but not yet committed. Returns
    what each returned, or the error it was refused with."""
    done = threading.Event()
    results: dict[str, object] = {}

    def held():
        with transaction.atomic():
            value = first()
            done.set()
            time.sleep(HOLD)
        return value

    def later():
        done.wait()
        return second()

    def run(name, work):
        try:
            results[name] = in_thread(work)
        except (ConflictError, UnprocessableError) as error:
            results[name] = error

    racers = [
        threading.Thread(target=run, args=("first", held)),
        threading.Thread(target=run, args=("second", later)),
    ]
    for t in racers:
        t.start()
    for t in racers:
        t.join(timeout=20)
    return [results.get("first"), results.get("second")]


def _slugs(keys: list[str]) -> list[str]:
    return [static_pages.slug_of(key) for key in keys]


def _save_menu(owner_id: int, key: str) -> None:
    item = {
        "target_type": "static_page",
        "category_id": None,
        "product_id": None,
        "brand_id": None,
        "collection_id": None,
        "campaign_page_id": None,
        "include_subcategories": False,
        "static_page": key,
        "builtin": None,
        "url": None,
        "label": "",
        "is_hidden": False,
        "children": [],
    }
    menu_admin.save(User.objects.get(pk=owner_id), "header", [item])


def _delete(owner_id: int, key: str) -> None:
    static_pages.delete(User.objects.get(pk=owner_id), key)


def _counts(key: str) -> tuple[int, int]:
    return (
        StaticPage.objects.filter(key=key).count(),
        MenuItem.objects.filter(static_page=key).count(),
    )


def test_two_pages_created_at_once_with_one_title_both_get_an_address():
    owner_id = in_thread(_owner)

    keys = _race(lambda: _page(owner_id), lambda: _page(owner_id))

    assert in_thread(_slugs, keys) == ["ayni", "ayni-2"]


def test_a_page_being_linked_into_a_menu_is_not_deleted():
    owner_id = in_thread(_owner)
    key = in_thread(_page, owner_id)

    _, refusal = _race(
        lambda: _save_menu(owner_id, key),
        lambda: _delete(owner_id, key),
    )

    assert isinstance(refusal, ConflictError), refusal
    assert refusal.code == "static_page_in_menu"
    assert in_thread(_counts, key) == (1, 1)


def test_a_menu_cannot_link_a_page_that_is_being_deleted():
    owner_id = in_thread(_owner)
    key = in_thread(_page, owner_id)

    _, refusal = _race(
        lambda: _delete(owner_id, key),
        lambda: _save_menu(owner_id, key),
    )

    assert isinstance(refusal, UnprocessableError), refusal
    assert in_thread(_counts, key) == (0, 0)
