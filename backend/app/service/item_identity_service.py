"""SQLAlchemy orchestration for item identity merges and alias lookup."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app import db
from app.models import (
    Association,
    History,
    Item,
    ItemAlias,
    RecipeItems,
    ShoppinglistItems,
)
from app.service.item_identity import (
    aggregate_purchase_trend,
    classify_product_name,
    ensure_merge_allowed,
    ItemIdentityError,
    normalize_product_name,
)
from app.util.description_merger import merge as merge_descriptions


@dataclass(slots=True)
class ItemMergeResult:
    alias: ItemAlias
    batch_id: str
    moved_history: int = 0
    moved_recipes: int = 0
    merged_recipes: int = 0
    moved_shopping_items: int = 0
    merged_shopping_items: int = 0
    moved_antecedent_rules: int = 0
    moved_consequent_rules: int = 0
    merged_association_rules: int = 0
    counts: dict[str, int] = field(default_factory=dict)


def new_merge_batch_id() -> str:
    return f"merge-{uuid.uuid4().hex[:24]}"


def alias_edges_for_household(household_id: int) -> list[tuple[int, int]]:
    return ItemAlias.edges_for_household(household_id)


def alias_records_for_household(household_id: int) -> list[dict[str, Any]]:
    return [alias.obj_to_dict() for alias in ItemAlias.all_from_household(household_id)]


def classify_household_item_name(household_id: int, name: str) -> dict[str, Any] | None:
    """Classify a receipt/expense spelling against active items and aliases."""
    active_items = [
        item.obj_to_dict()
        for item in Item.query.filter(Item.household_id == household_id)
        .order_by(Item.id.asc())
        .all()
    ]
    aliases = alias_records_for_household(household_id)
    return classify_product_name(name, active_items, aliases)


def purchase_trend_for_history(
    household_id: int,
    bucket: str = "month",
    include_amount: bool = False,
) -> dict[str, Any]:
    """Aggregate shopping history after resolving retired alias identities.

    The core trend helper accepts optional ``amount``/``created_at`` fields for
    extended purchase records.  Stock KitchenOwl history records contain the
    event timestamp but no monetary amount, so the default aggregation is a
    count-only trend.
    """
    records: list[dict[str, Any]] = []
    query = History.query.join(Item, History.item_id == Item.id).filter(
        Item.household_id == household_id
    )
    for history in query.all():
        record: dict[str, Any] = {
            "item_id": history.item_id,
            "created_at": history.created_at,
        }
        if include_amount and hasattr(history, "amount"):
            record["amount"] = getattr(history, "amount") or 0.0
        records.append(record)

    return aggregate_purchase_trend(
        records,
        edges=alias_edges_for_household(household_id),
        bucket=bucket,
    )


def _move_recipe_items(target: Item, source: Item) -> tuple[int, int]:
    moved = 0
    merged = 0
    for recipe_item in RecipeItems.query.filter(RecipeItems.item_id == source.id).all():
        existing = RecipeItems.find_by_ids(recipe_item.recipe_id, target.id)
        if existing is not None:
            existing.description = merge_descriptions(
                existing.description or "", recipe_item.description or ""
            )
            db.session.delete(recipe_item)
            merged += 1
        else:
            recipe_item.item_id = target.id
            db.session.add(recipe_item)
            moved += 1
    return moved, merged


def _move_shopping_items(target: Item, source: Item) -> tuple[int, int]:
    moved = 0
    merged = 0
    for shopping_item in ShoppinglistItems.query.filter(
        ShoppinglistItems.item_id == source.id
    ).all():
        existing = ShoppinglistItems.find_by_ids(
            shopping_item.shoppinglist_id, target.id
        )
        if existing is not None:
            existing.description = merge_descriptions(
                existing.description or "", shopping_item.description or ""
            )
            db.session.delete(shopping_item)
            merged += 1
        else:
            shopping_item.item_id = target.id
            db.session.add(shopping_item)
            moved += 1
    return moved, merged


def _move_associations(target: Item, source: Item) -> tuple[int, int, int]:
    moved_antecedent = 0
    moved_consequent = 0
    merged_rules = 0

    for rule in Association.query.filter(Association.antecedent_id == source.id).all():
        duplicate = Association.query.filter(
            Association.antecedent_id == target.id,
            Association.consequent_id == rule.consequent_id,
        ).first()
        if duplicate is not None:
            db.session.delete(rule)
            merged_rules += 1
        else:
            rule.antecedent_id = target.id
            db.session.add(rule)
            moved_antecedent += 1

    for rule in Association.query.filter(Association.consequent_id == source.id).all():
        duplicate = Association.query.filter(
            Association.antecedent_id == rule.antecedent_id,
            Association.consequent_id == target.id,
        ).first()
        if duplicate is not None:
            db.session.delete(rule)
            merged_rules += 1
        else:
            rule.consequent_id = target.id
            db.session.add(rule)
            moved_consequent += 1

    return moved_antecedent, moved_consequent, merged_rules


def merge_item_identities(
    target: Item,
    source: Item,
    *,
    batch_id: str | None = None,
    reason: str = "manual_merge",
    delete_source: bool = True,
) -> ItemMergeResult:
    """Merge ``source`` into ``target`` atomically and record an alias.

    Cycle/duplicate validation happens before any row is changed.  History,
    shopping-list rows, recipe ingredients and association rules are moved to
    the surviving primary key.  The source catalog item is removed after its
    identity has been preserved in ``item_alias``.
    """
    if target.household_id != source.household_id:
        raise ItemIdentityError("Cannot merge items from different households")

    edges = alias_edges_for_household(target.household_id)
    # Raises ItemIdentityCycleError / ItemAlreadyMergedError before writes.
    ensure_merge_allowed(edges, source.id, target.id)

    batch = batch_id or new_merge_batch_id()

    if not target.default_key and source.default_key:
        target.default_key = source.default_key
    if not target.category_id and source.category_id:
        target.category_id = source.category_id
    if not target.icon and source.icon:
        target.icon = source.icon

    moved_recipes, merged_recipes = _move_recipe_items(target, source)
    moved_shopping, merged_shopping = _move_shopping_items(target, source)

    history_rows = History.query.filter(History.item_id == source.id).all()
    for history in history_rows:
        history.item_id = target.id
        db.session.add(history)
    moved_history = len(history_rows)

    (
        moved_antecedent,
        moved_consequent,
        merged_associations,
    ) = _move_associations(target, source)

    alias = ItemAlias(
        household_id=target.household_id,
        target_item_id=target.id,
        source_item_id=source.id,
        source_name=source.name[:128],
        target_name=target.name[:128],
        normalized_source_name=normalize_product_name(source.name)[:128],
        merge_batch_id=batch,
        reason=reason[:64],
    )
    db.session.add(alias)
    db.session.add(target)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    # Delete the retired catalog row in a second unit of work after all
    # referencing rows have been committed with their new primary keys.  This
    # lets SQLAlchemy's delete-orphan cascades reload empty source
    # collections instead of treating in-session moved rows as orphans.
    if delete_source:
        try:
            db.session.delete(source)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

    counts = {
        "moved_history": moved_history,
        "moved_recipes": moved_recipes,
        "merged_recipes": merged_recipes,
        "moved_shopping_items": moved_shopping,
        "merged_shopping_items": merged_shopping,
        "moved_antecedent_rules": moved_antecedent,
        "moved_consequent_rules": moved_consequent,
        "merged_association_rules": merged_associations,
    }
    return ItemMergeResult(
        alias=alias,
        batch_id=batch,
        **counts,
        counts=counts,
    )
