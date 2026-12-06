"""Persistence and orchestration for mergeable recipe scrape drafts."""

from __future__ import annotations

import uuid
from typing import Any

from flask import current_app

from app import db
from app.errors import InvalidUsage, NotFoundRequest
from app.models import (
    Item,
    Recipe,
    RecipeItems,
    RecipeScrapeDraft,
    RecipeScrapeRequest,
    RecipeTags,
    Tag,
)
from app.models.recipe import RecipeVisibility
from app.service.recipe_scrape_merge import (
    merge_scrape_payload,
    normalize_scrape_url,
    scrape_url_fingerprint,
)


def new_request_id() -> str:
    return uuid.uuid4().hex


def prepare_attempt(
    household_id: int,
    url: str,
    *,
    request_id: str | None = None,
    draft_id: int | None = None,
    parent_request_id: str | None = None,
) -> tuple[RecipeScrapeDraft, RecipeScrapeRequest]:
    """Find or create the canonical draft/request identity for a retry chain."""
    normalized_url = normalize_scrape_url(url)
    fingerprint = scrape_url_fingerprint(url)
    submitted_url = url.strip()[:2048]

    current_request: RecipeScrapeRequest | None = None
    if request_id:
        current_request = RecipeScrapeRequest.find_by_request_id(request_id)
        if current_request and current_request.household_id != household_id:
            raise NotFoundRequest()

    parent_request: RecipeScrapeRequest | None = None
    if parent_request_id:
        parent_request = RecipeScrapeRequest.find_by_request_id(parent_request_id)
        if parent_request and parent_request.household_id != household_id:
            raise NotFoundRequest()

    draft: RecipeScrapeDraft | None = None
    if draft_id is not None:
        draft = RecipeScrapeDraft.find_by_id(draft_id)
        if not draft or draft.household_id != household_id:
            raise NotFoundRequest()
    elif current_request and current_request.draft_id:
        draft = RecipeScrapeDraft.find_by_id(current_request.draft_id)
    elif parent_request and parent_request.draft_id:
        draft = RecipeScrapeDraft.find_by_id(parent_request.draft_id)
    else:
        draft = RecipeScrapeDraft.find_by_fingerprint(household_id, fingerprint)

    if draft is None:
        draft = RecipeScrapeDraft(
            household_id=household_id,
            url=submitted_url,
            normalized_url=normalized_url[:2048],
            url_fingerprint=fingerprint,
            status="scraping",
            root_request_id=request_id or parent_request_id,
            attempt_count=0,
        )
        db.session.add(draft)
        db.session.flush()
    else:
        draft.url = submitted_url
        draft.normalized_url = normalized_url[:2048]
        draft.status = "scraping"
        draft.error = None
        if not draft.root_request_id:
            draft.root_request_id = request_id or parent_request_id

    if current_request is None:
        attempt_number = draft.attempt_count + 1
        current_request = RecipeScrapeRequest(
            draft_id=draft.id,
            household_id=household_id,
            request_id=request_id or new_request_id(),
            parent_request_id=parent_request_id
            or draft.last_request_id
            or draft.root_request_id,
            attempt_number=attempt_number,
            url=submitted_url,
            status="started",
        )
        db.session.add(current_request)
        draft.attempt_count = attempt_number
    else:
        current_request.draft_id = draft.id
        if current_request.status == "failed":
            current_request.status = "started"
            current_request.error = None

    draft.last_request_id = current_request.request_id
    if not draft.root_request_id:
        draft.root_request_id = current_request.request_id

    db.session.commit()
    return draft, current_request


def apply_scrape_result(
    draft: RecipeScrapeDraft,
    request: RecipeScrapeRequest,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Merge a successful scrape into the draft and return client payload."""
    merged_payload, merge_report = merge_scrape_payload(
        draft.scrape_payload(),
        payload,
        draft.user_field_list(),
        draft.edited_item_key_list(),
        confirm_steps=draft.confirm_steps,
    )

    draft.set_payload(
        recipe=merged_payload["recipe"],
        items=merged_payload["items"],
    )
    draft.status = "converted" if draft.recipe_id else "ready"
    draft.error = None
    request.mark_succeeded()
    db.session.commit()

    return {
        "recipe": merged_payload["recipe"],
        "items": merged_payload["items"],
        "draft_id": draft.id,
        "scrape_request_id": request.request_id,
        "root_request_id": draft.root_request_id,
        "attempt_count": draft.attempt_count,
        "merge": merge_report,
    }


def record_failure(
    draft: RecipeScrapeDraft | None,
    request: RecipeScrapeRequest | None,
    error: str | Exception | None,
) -> None:
    message = str(error or "Recipe scrape failed")[:2000]
    if draft is not None:
        # Keep the previous mergeable payload and user edits.  A failed retry
        # only records that this attempt did not produce a replacement.
        draft.status = "failed"
        draft.error = message
        db.session.add(draft)
    if request is not None:
        request.mark_failed(message)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to persist scrape draft failure")


def apply_client_update(
    draft: RecipeScrapeDraft,
    *,
    recipe: dict[str, Any] | None = None,
    items: dict[str, Any] | None = None,
    edited_fields: list[str] | None = None,
    edited_item_keys: list[str] | None = None,
    confirm_steps: bool = False,
) -> RecipeScrapeDraft:
    if recipe is not None:
        draft.set_payload(recipe=recipe)
    if items is not None:
        draft.set_payload(items=items)
    if edited_fields:
        draft.add_user_fields(edited_fields)
    if edited_item_keys:
        draft.add_edited_item_keys(edited_item_keys)
    if confirm_steps:
        draft.confirm_steps = True
        draft.add_user_fields(["description"])
    if draft.status != "converted":
        draft.status = "draft"
    draft.error = None
    db.session.commit()
    return draft


def bind_recipe(draft: RecipeScrapeDraft, recipe: Recipe) -> None:
    draft.recipe_id = recipe.id
    draft.status = "converted"
    draft.error = None
    recipe_data = draft.recipe_payload()
    # Keep the draft's mergeable ingredient map, but reflect the final saved
    # recipe fields (including user-edited steps) on the draft snapshot.
    recipe_data.update(
        {
            "id": recipe.id,
            "name": recipe.name,
            "description": recipe.description,
            "time": recipe.time,
            "cook_time": recipe.cook_time,
            "prep_time": recipe.prep_time,
            "yields": recipe.yields,
            "source": recipe.source,
            "photo": recipe.photo,
            "visibility": recipe.visibility.value,
            "household_id": recipe.household_id,
        }
    )
    draft.set_payload(recipe=recipe_data)
    db.session.commit()


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        result = int(value)
        return result if result >= 0 else default
    except (TypeError, ValueError):
        return default


def _resolve_draft_item(household_id: int, entry: dict[str, Any]) -> Item | None:
    item_id = entry.get("id")
    if item_id:
        item = Item.find_by_id(int(item_id))
        if item and item.household_id == household_id:
            return item

    name = str(entry.get("name") or "").strip()[:128]
    if not name:
        return None
    item = Item.find_by_name(household_id, name)
    if not item:
        item = Item.create_by_name(household_id, name)
    return item


def _merge_description(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    try:
        from app.util.description_merger import merge as merge_descriptions

        return merge_descriptions(left, right)
    except Exception:
        return f"{left}; {right}"


def convert_draft_to_recipe(draft: RecipeScrapeDraft) -> Recipe:
    """Create the single canonical recipe represented by a draft."""
    if draft.recipe_id:
        existing = Recipe.find_by_id(draft.recipe_id)
        if existing:
            return existing

    recipe_data = draft.recipe_payload()
    name = str(recipe_data.get("name") or "").strip()[:128]
    if not name:
        raise InvalidUsage("Recipe name is required")

    recipe = Recipe()
    recipe.name = name
    recipe.description = str(recipe_data.get("description") or "")
    recipe.household_id = draft.household_id
    recipe.time = _coerce_int(recipe_data.get("time"))
    recipe.cook_time = _coerce_int(recipe_data.get("cook_time"))
    recipe.prep_time = _coerce_int(recipe_data.get("prep_time"))
    recipe.yields = _coerce_int(recipe_data.get("yields"))
    recipe.source = str(recipe_data.get("source") or draft.url or "")

    visibility = recipe_data.get("visibility")
    if isinstance(visibility, int) and 0 <= visibility <= 2:
        recipe.visibility = RecipeVisibility(visibility)
    else:
        recipe.visibility = RecipeVisibility.PRIVATE

    photo = recipe_data.get("photo")
    if photo:
        from app.service.file_has_access_or_download import (
            file_has_access_or_download,
        )

        try:
            recipe.photo = file_has_access_or_download(str(photo), None)
        except Exception:
            current_app.logger.exception("Failed to download draft recipe photo")
            recipe.photo = None

    recipe.save()

    # Multiple scrape keys can resolve to the same household Item.  Collapse
    # them before inserting RecipeItems so the shopping list always has one
    # stable binding for the canonical recipe.
    resolved_items: dict[int, dict[str, Any]] = {}
    for entry in draft.items_payload().values():
        if not isinstance(entry, dict):
            continue
        item = _resolve_draft_item(draft.household_id, entry)
        if item is None:
            continue
        description = str(entry.get("description") or "")
        optional = bool(entry.get("optional", False))
        if item.id in resolved_items:
            existing = resolved_items[item.id]
            existing["description"] = _merge_description(
                existing["description"], description
            )
            existing["optional"] = existing["optional"] or optional
        else:
            resolved_items[item.id] = {
                "description": description,
                "optional": optional,
            }

    for item_id, item_data in resolved_items.items():
        con = RecipeItems(
            description=item_data["description"],
            optional=item_data["optional"],
        )
        con.item = Item.find_by_id(item_id)
        con.recipe = recipe
        con.save()

    tag_names: list[str] = []
    raw_tags = recipe_data.get("tags") or []
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            tag_name = tag.get("name") if isinstance(tag, dict) else tag
            tag_name = str(tag_name or "").strip()[:128]
            if tag_name and tag_name not in tag_names:
                tag_names.append(tag_name)
    for tag_name in tag_names:
        tag = Tag.find_by_name(draft.household_id, tag_name)
        if not tag:
            tag = Tag.create_by_name(draft.household_id, tag_name)
        con = RecipeTags()
        con.tag = tag
        con.recipe = recipe
        con.save()

    bind_recipe(draft, recipe)
    return recipe
