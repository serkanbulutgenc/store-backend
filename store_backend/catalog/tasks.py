from celery import shared_task

from store_backend.services import media


@shared_task
def process_product_image(image_id: int) -> None:
    """Make the WebP derivatives of one uploaded image."""
    media.process(image_id)


@shared_task
def process_category_image(category_id: int) -> None:
    """Make the WebP derivatives of a Category's uploaded image."""
    from store_backend.services import categories  # noqa: PLC0415

    categories.process_image(category_id)


@shared_task
def process_collection_image(collection_id: int) -> None:
    """Make the WebP derivatives of a Collection's uploaded cover image."""
    from store_backend.services import collection_admin  # noqa: PLC0415

    collection_admin.process_image(collection_id)


@shared_task
def process_campaign_page_image(page_id: int) -> None:
    """Make the WebP derivatives of a Campaign page's uploaded cover image."""
    from store_backend.services import campaign_pages  # noqa: PLC0415

    campaign_pages.process_image(page_id)


@shared_task
def process_brand_logo(brand_id: int) -> None:
    """Make the WebP derivatives of a Brand's uploaded logo."""
    from store_backend.services import brand_logo  # noqa: PLC0415

    brand_logo.process(brand_id)


@shared_task
def purge_removed_files() -> int:
    """Delete files whose grace period after an image delete has passed."""
    return media.purge_removed_files()


@shared_task
def process_banner_image(banner_id: int, which: str = "image") -> None:
    """Make the WebP derivatives of a Banner's uploaded image (`image` or `mobile`)."""
    from store_backend.services import banners  # noqa: PLC0415

    banners.process_image(banner_id, which)


@shared_task
def import_chunk(run_id: int) -> None:
    """Create the next chunk of an XML import run, then queue the one after it."""
    from store_backend.services import xml_import_apply  # noqa: PLC0415

    try:
        more = xml_import_apply.process_chunk(run_id)
    except Exception:
        xml_import_apply.fail(run_id)
        raise
    if more:
        import_chunk.delay(run_id)


@shared_task
def fetch_due_sources() -> dict[str, int]:
    """Fetch the XML Import sources whose schedule says it is time (every 5 minutes)."""
    from store_backend.services import import_scheduled  # noqa: PLC0415

    return import_scheduled.sweep()


@shared_task
def date_campaign_boundaries() -> None:
    """Move the date of Products whose Campaign has just started or ended."""
    from store_backend.services import campaign_admin  # noqa: PLC0415

    campaign_admin.date_boundaries()
