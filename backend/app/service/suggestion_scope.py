"""Suggestion scoping for purchase-history driven item suggestions.

Suggestion runs must be bound to the household, shopping list, the currently
selected category and a version of the user-visible item/category catalog.
Results produced for an older scope are kept as diagnostic data only and must
never be served as active suggestions of another household or catalog version.

The helpers in this module only rely on the Python standard library.  The
SQLAlchemy/Flask integration lives behind lazy imports so that the version
contract can be verified in environments without the full backend stack.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

#: Response header carrying the scope a suggestion response was produced for.
SCOPE_HEADER = "X-Suggestion-Scope"
#: Response header carrying the lifecycle status of the served suggestion run.
SCOPE_STATUS_HEADER = "X-Suggestion-Scope-Status"

STATUS_ACTIVE = "active"
STATUS_STALE = "stale"
STATUS_DIAGNOSTIC = "diagnostic"


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def _mapping_get(record: Any, key: str, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(key, default)
    return getattr(record, key, default)


def catalog_version(
    items: Sequence[Any],
    categories: Sequence[Any],
) -> str:
    """Hash the user-visible catalog semantics of a household.

    Only fields that a user can observe and edit participate in the version:

    * items: ``id``, ``name``, ``category_id`` and the explicit
      ``manual_ordering`` overlay;
    * categories: ``id``, ``name`` and ``ordering``.

    The algorithmically computed ``Item.ordering`` and ``Item.support`` columns
    are intentionally excluded: they are written by the suggestion/ordering
    jobs themselves and must not make a freshly published run look stale.
    """
    item_snapshot = sorted(
        (
            (
                _mapping_get(item, "id"),
                _mapping_get(item, "name"),
                _mapping_get(item, "category_id") or 0,
                _mapping_get(item, "manual_ordering") or 0,
            )
            for item in items
        ),
        key=lambda row: row[0],
    )
    category_snapshot = sorted(
        (
            (
                _mapping_get(category, "id"),
                _mapping_get(category, "name"),
                _mapping_get(category, "ordering") or 0,
            )
            for category in categories
        ),
        key=lambda row: row[0],
    )
    payload = _canonical_json(
        {"items": item_snapshot, "categories": category_snapshot}
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def build_scope(
    household_id: int,
    category_id: int | None,
    shoppinglist_id: int | None,
    version: str,
) -> str:
    """Build the canonical scope epoch identifier."""
    return (
        f"h{household_id}-c{category_id or 0}-l{shoppinglist_id or 0}-v{version}"
    )


@dataclass(frozen=True)
class ParsedScope:
    household_id: int
    category_id: int
    shoppinglist_id: int
    catalog_version: str

    @property
    def epoch(self) -> str:
        return build_scope(
            self.household_id,
            self.category_id,
            self.shoppinglist_id,
            self.catalog_version,
        )


def parse_scope(epoch: str) -> ParsedScope | None:
    """Parse a scope epoch, returning ``None`` when it does not match."""
    if not epoch:
        return None
    parts: dict[str, str] = {}
    for segment in epoch.split("-"):
        if len(segment) < 2 or segment[0] not in {"h", "c", "l", "v"}:
            return None
        parts[segment[0]] = segment[1:]
    if not {"h", "c", "l", "v"}.issubset(parts):
        return None
    try:
        return ParsedScope(
            household_id=int(parts["h"]),
            category_id=int(parts["c"]),
            shoppinglist_id=int(parts["l"]),
            catalog_version=parts["v"],
        )
    except ValueError:
        return None


def scope_matches(
    epoch: str | None,
    household_id: int,
    shoppinglist_id: int | None,
    category_id: int | None = None,
    version: str | None = None,
) -> bool:
    """Return whether ``epoch`` is the active scope of the given context."""
    parsed = parse_scope(epoch or "")
    if parsed is None or parsed.household_id != household_id:
        return False
    if parsed.shoppinglist_id != (shoppinglist_id or 0):
        return False
    if category_id is not None and parsed.category_id != (category_id or 0):
        return False
    if version is not None and parsed.catalog_version != version:
        return False
    return True


def is_cross_household(epoch: str | None, household_id: int) -> bool:
    """True when a stored epoch belongs to a different household."""
    parsed = parse_scope(epoch or "")
    return parsed is not None and parsed.household_id != household_id


def dedupe_suggestions(items: Iterable[Any]) -> list[Any]:
    """De-duplicate suggestion entries while keeping the ranking order."""
    result: list[Any] = []
    seen: set[int] = set()
    for item in items:
        item_id = _mapping_get(item, "id")
        if item_id is None:
            result.append(item)
            continue
        if item_id in seen:
            continue
        seen.add(item_id)
        result.append(item)
    return result


def has_manual_ordering(item: Any) -> bool:
    return bool(_mapping_get(item, "manual_ordering"))


def apply_manual_overlay(items: Sequence[Any]) -> list[Any]:
    """Order items with an explicit manual overlay before algorithmic ones.

    Manually ordered items keep their configured priority, the remaining items
    preserve their relative (algorithmic) order behind the overlay.
    """
    manual = sorted(
        (item for item in items if has_manual_ordering(item)),
        key=lambda item: (
            _mapping_get(item, "manual_ordering"),
            _mapping_get(item, "name") or "",
        ),
    )
    algorithmic = [item for item in items if not has_manual_ordering(item)]
    return manual + algorithmic


# ---------------------------------------------------------------------------
# SQLAlchemy / Flask integration (lazy imports keep the module importable
# without the backend dependencies installed).
# ---------------------------------------------------------------------------


def current_catalog_snapshot(household_id: int) -> tuple[list[Any], list[Any]]:
    from app.models import Category, Item

    items = (
        Item.query.filter(Item.household_id == household_id)
        .order_by(Item.id)
        .all()
    )
    categories = (
        Category.query.filter(Category.household_id == household_id)
        .order_by(Category.id)
        .all()
    )
    return items, categories


def current_catalog_version(household_id: int) -> str:
    items, categories = current_catalog_snapshot(household_id)
    return catalog_version(items, categories)


def current_scope(
    household_id: int,
    shoppinglist_id: int | None,
    category_id: int | None = None,
) -> str:
    return build_scope(
        household_id,
        category_id,
        shoppinglist_id,
        current_catalog_version(household_id),
    )
