from django.core.management.base import BaseCommand

from store_backend.services import media


class Command(BaseCommand):
    help = (
        "Make the full-width copy of Product photos processed before there was one. "
        "Run once after upgrading; running it again changes nothing."
    )

    def handle(self, *args, **options):
        added, failed = media.add_full_width_copies()
        self.stdout.write(f"{added} photo(s) given a full-width copy.")
        if failed:
            ids = ", ".join(str(pk) for pk in failed)
            self.stderr.write(f"Could not read the original of photo(s): {ids}")
