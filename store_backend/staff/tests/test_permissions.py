from django.contrib.auth.models import Group
from django.contrib.auth.models import Permission

from store_backend.staff.permissions import OWNER_ONLY
from store_backend.staff.permissions import Perm


def codenames(group_name: str) -> set[str]:
    group = Group.objects.get(name=group_name)
    return set(
        group.permissions.filter(content_type__app_label="staff").values_list(
            "codename",
            flat=True,
        ),
    )


def test_owner_and_staff_groups_are_seeded_by_migration(db):
    assert Group.objects.filter(name__in=["Owner", "Staff"]).count() == 2  # noqa: PLR2004


def test_owner_has_every_named_permission(db):
    assert codenames("Owner") == {p.value for p in Perm}


def test_no_permission_is_left_from_suppliers(db):
    assert not Permission.objects.filter(codename="manage_suppliers").exists()


def test_staff_has_everything_except_owner_only(db):
    assert codenames("Staff") == {p.value for p in Perm} - {p.value for p in OWNER_ONLY}


def test_owner_only_permissions_match_the_prd(db):
    assert {p.name for p in OWNER_ONLY} == {
        "MANAGE_SETTINGS",
        "MANAGE_STAFF_USERS",
        "MANAGE_COLOURS",
        "MANAGE_OPTIONS",
        "VIEW_COST_PRICES",
        "ARCHIVE_PRODUCTS",
        "RECORD_REFUNDS",
        "CANCEL_PAID_ORDERS",
        "MANAGE_ACCOUNT_DELETIONS",
        "EXPORT_ACCOUNTANT_CSV",
        "VIEW_AUDIT_LOG",
        "IMPORT_CATALOGUE",
        "MANAGE_STATIC_PAGES",
        "MANAGE_PRODUCT_CLASSES",
        "MANAGE_ATTRIBUTES",
        "RESTRUCTURE_CATEGORIES",
        "DELETE_CATALOGUE",
        "MANAGE_VOUCHERS",
        "MANAGE_MENUS",
        "MANAGE_COLLECTIONS",
        "MANAGE_CAMPAIGNS",
        "MANAGE_BANNERS",
        "MANAGE_CAMPAIGN_PAGES",
        "MANAGE_CONTACT",
        "MANAGE_HOMEPAGE",
    }


def test_marking_paid_is_a_staff_permission(db):
    assert Perm.MARK_PAID.value in codenames("Staff")


def test_staff_may_edit_static_pages_but_not_manage_them(db):
    assert Perm.EDIT_STATIC_PAGES.value in codenames("Staff")
    assert Perm.MANAGE_STATIC_PAGES.value not in codenames("Staff")
