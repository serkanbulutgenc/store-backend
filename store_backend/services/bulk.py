"""One batch action over many items (ADR 0015).

Each item goes through the same service function as the single action, in its own
savepoint: an expected failure rolls back that item only and is reported against it.
Anything else is a bug and fails the whole request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Literal

from django.db import transaction

from store_backend.api.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable

MAX_ITEMS = 100  # one Dashboard page

Outcome = Literal["ok", "skipped", "failed"]
SKIPPED: Outcome = "skipped"


def apply[T](
    items: Iterable[T],
    action: Callable[[T], object],
) -> list[tuple[T, Outcome, str | None, str | None]]:
    """`(item, outcome, error code, error message)` for each item, in order.

    `action` returns `SKIPPED` for an item already in the target state.
    """
    results = []
    for item in items:
        try:
            with transaction.atomic():
                done = action(item)
        except ApiError as error:
            results.append((item, "failed", error.code, error.message))
        else:
            outcome: Outcome = SKIPPED if done == SKIPPED else "ok"
            results.append((item, outcome, None, None))
    return results
