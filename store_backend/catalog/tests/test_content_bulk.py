"""Submit, withdraw, publish and unpublish in bulk (ADR 0015) for the content under
the approval rule: Collections, Banners, Static pages and Campaign pages."""

from dataclasses import dataclass
from http import HTTPStatus

import pytest

from store_backend.catalog.models import Banner
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db


@dataclass(frozen=True)
class Content:
    url: str
    body: dict
    key: str  # what names an item in URLs and in a batch
    missing: object  # a key nothing has
    audit: str  # prefix of the audit actions
    state_code: str
    submitter_code: str


CONTENT = {
    "collections": Content(
        "/api/admin/collections",
        {"name": "Yaz"},
        "id",
        999999,
        "collection",
        "collection_state",
        "collection_not_submitter",
    ),
    "banners": Content(
        "/api/admin/banners",
        {"slot": "announcement", "message": "Yaz"},
        "id",
        999999,
        "approval",
        "approval_state",
        "approval_not_submitter",
    ),
    "campaign-pages": Content(
        "/api/admin/campaign-pages",
        {"title": "Yaz"},
        "id",
        999999,
        "approval",
        "approval_state",
        "approval_not_submitter",
    ),
    "static-pages": Content(
        "/api/admin/static-pages",
        {"title": "Yaz", "body": "Metin."},
        "page",
        "yok",
        "approval",
        "approval_state",
        "approval_not_submitter",
    ),
}


@pytest.fixture(params=list(CONTENT))
def content(request):
    return CONTENT[request.param]


@pytest.fixture
def staff(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def boss(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def make(client, content, **fields):
    response = client.post(content.url, {**content.body, **fields})
    assert response.status_code == HTTPStatus.CREATED, response.content
    return response.json()[content.key]


def status_of(client, content, key):
    return client.get(f"{content.url}/{key}").json()["status"]


def audited(content, action):
    return AuditEntry.objects.filter(action=f"{content.audit}_{action}").count()


def batch(client, content, action, ids):
    return client.post(f"{content.url}/bulk/{action}", {"ids": ids})


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return [(r["id"], r["outcome"], r["code"]) for r in response.json()]


def test_a_batch_submits_what_it_can_and_says_why_not(content, staff):
    draft, waiting = make(staff, content), make(staff, content)
    assert staff.post(f"{content.url}/{waiting}/submit").status_code == HTTPStatus.OK
    before = audited(content, "submitted")

    response = batch(staff, content, "submit", [waiting, draft, content.missing])

    assert results(response) == [
        (waiting, "failed", content.state_code),
        (draft, "ok", None),
        (content.missing, "failed", "not_found"),
    ]
    assert all(r["message"] for r in response.json() if r["outcome"] == "failed")
    assert status_of(staff, content, draft) == "pending_approval"
    assert audited(content, "submitted") == before + 1


def test_a_batch_withdraws_only_what_the_caller_submitted(content, staff, api_for):
    mine, draft = make(staff, content), make(staff, content)
    other = api_for(staff_member("Staff"))
    theirs = make(
        other,
        content,
        **{k: "Kış" for k in ("name", "title") if k in content.body},
    )
    staff.post(f"{content.url}/{mine}/submit")
    other.post(f"{content.url}/{theirs}/submit")

    response = batch(staff, content, "withdraw", [theirs, draft, mine])

    assert results(response) == [
        (theirs, "failed", content.submitter_code),
        (draft, "failed", content.state_code),
        (mine, "ok", None),
    ]
    assert status_of(staff, content, mine) == "draft"
    assert status_of(staff, content, theirs) == "pending_approval"
    assert audited(content, "withdrawn") == 1


def test_a_batch_publishes_drafts_and_unpublished_ones(content, boss):
    draft, live = make(boss, content), make(boss, content)
    down = make(boss, content)
    for key, moves in ((live, ["publish"]), (down, ["publish", "unpublish"])):
        for move in moves:
            response = boss.post(f"{content.url}/{key}/{move}")
            assert response.status_code == HTTPStatus.OK, response.content
    before = audited(content, "published")

    response = batch(boss, content, "publish", [draft, live, down])

    assert results(response) == [
        (draft, "ok", None),
        (live, "failed", content.state_code),
        (down, "ok", None),
    ]
    assert status_of(boss, content, draft) == "published"
    assert status_of(boss, content, down) == "published"
    assert audited(content, "published") == before + 2


def test_a_batch_takes_down_only_what_is_live(content, boss):
    live, draft = make(boss, content), make(boss, content)
    boss.post(f"{content.url}/{live}/publish")

    response = batch(boss, content, "unpublish", [draft, live])

    assert results(response) == [
        (draft, "failed", content.state_code),
        (live, "ok", None),
    ]
    assert status_of(boss, content, live) == "unpublished"
    assert audited(content, "unpublished") == 1


@pytest.mark.parametrize("action", ["publish", "unpublish"])
def test_only_the_owner_publishes_and_unpublishes_in_bulk(content, staff, action):
    key = make(staff, content)

    response = batch(staff, content, action, [key])

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert status_of(staff, content, key) == "draft"


@pytest.mark.parametrize("action", ["submit", "withdraw", "publish", "unpublish"])
@pytest.mark.parametrize("size", ["none", "too-many", "twice"])
def test_a_batch_is_one_page_of_different_items(content, boss, action, size):
    one = 1 if content.key == "id" else "a"
    many = list(range(101)) if content.key == "id" else [f"p{i}" for i in range(101)]
    ids = {"none": [], "too-many": many, "twice": [one, one]}[size]

    response = batch(boss, content, action, ids)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


@pytest.mark.parametrize("action", ["submit", "withdraw"])
def test_a_batch_needs_the_single_actions_permission(content, api_for, action):
    user = staff_member("Staff")
    for group in user.groups.all():
        group.permissions.remove(
            *group.permissions.filter(codename__startswith="edit_"),
        )

    response = batch(api_for(user), content, action, [content.missing])

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content


def test_a_pending_change_keeps_its_item_live(content, staff, boss):
    key = make(boss, content)
    boss.post(f"{content.url}/{key}/publish")
    field = next(f for f in ("name", "message", "title") if f in content.body)
    edited = staff.patch(f"{content.url}/{key}", {field: "Güz"})
    assert edited.status_code == HTTPStatus.OK, edited.content

    response = batch(boss, content, "unpublish", [key])

    code = (
        "collection_has_pending_change"
        if content.audit == "collection"
        else "approval_has_pending_change"
    )
    assert results(response) == [(key, "failed", code)]
    assert status_of(boss, content, key) == "published"


def test_a_batch_keeps_the_static_page_rules(staff, boss):
    pages = CONTENT["static-pages"]
    empty = make(staff, pages, title="Boş", body="")
    listed = boss.get(pages.url).json()
    required = next(p["page"] for p in listed if p["is_required"])

    assert results(batch(staff, pages, "submit", [empty, required])) == [
        (empty, "failed", "validation_error"),
        (required, "failed", "static_page_required"),
    ]
    assert results(batch(boss, pages, "publish", [empty])) == [
        (empty, "failed", "validation_error"),
    ]
    assert status_of(boss, pages, empty) == "draft"
    assert results(batch(boss, pages, "unpublish", [required])) == [
        (required, "failed", "static_page_required"),
    ]


@pytest.mark.parametrize("action", ["submit", "publish"])
def test_a_batch_leaves_the_layouts_banners_alone(boss, action):
    hidden = Banner.objects.create(slot=Banner.Slot.LAYOUT)
    banners = CONTENT["banners"]

    response = batch(boss, banners, action, [hidden.pk])

    assert results(response) == [(hidden.pk, "failed", "not_found")]
    hidden.refresh_from_db()
    assert hidden.status == "draft"
