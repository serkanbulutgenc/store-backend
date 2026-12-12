"""Staff-only Dashboard API at /api/admin/.

Identified by the allauth session token (`X-Session-Token`), like the rest of the
Start proxy traffic. Each endpoint declares one named permission with
`auth=requires(Perm.X)`; an endpoint that does not is closed to everyone.
"""

from store_backend.api.base import create_api
from store_backend.api.permissions import UndeclaredPermission

admin_api = create_api(
    title="Aura Tekstil Admin API",
    urls_namespace="admin_api",
    auth=UndeclaredPermission(),
)

admin_api.add_router("/", "store_backend.staff.api.router")
admin_api.add_router("/", "store_backend.staff.approvals_api.router")
admin_api.add_router("/", "store_backend.catalog.api.router")
admin_api.add_router("/", "store_backend.catalog.options_api.router")
admin_api.add_router("/", "store_backend.catalog.import_api.router")
admin_api.add_router("/", "store_backend.catalog.import_source_api.router")
admin_api.add_router("/", "store_backend.catalog.collections_api.router")
admin_api.add_router("/", "store_backend.catalog.homepage_admin_api.router")
admin_api.add_router("/", "store_backend.catalog.campaigns_api.router")
admin_api.add_router("/", "store_backend.catalog.basket_campaigns_api.router")
admin_api.add_router("/", "store_backend.catalog.banners_api.router")
admin_api.add_router("/", "store_backend.catalog.campaign_pages_api.router")
admin_api.add_router("/", "store_backend.shop.api.router")
admin_api.add_router("/", "store_backend.shop.shipping_api.router")
admin_api.add_router("/", "store_backend.shop.orders_api.router")
admin_api.add_router("/", "store_backend.shop.customers_api.router")
admin_api.add_router("/", "store_backend.shop.home_api.router")
admin_api.add_router("/", "store_backend.shop.static_pages_admin_api.router")
admin_api.add_router("/", "store_backend.shop.reviews_admin_api.router")
admin_api.add_router("/", "store_backend.shop.vouchers_admin_api.router")
admin_api.add_router("/", "store_backend.shop.menus_admin_api.router")
admin_api.add_router("/", "store_backend.shop.contact_admin_api.router")
admin_api.add_router("/", "store_backend.shop.export_api.router")
admin_api.add_router("/", "store_backend.shop.reports_api.router")
