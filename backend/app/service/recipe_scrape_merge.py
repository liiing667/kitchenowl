"""Field-level merging for resumable recipe scrapes.

The scraper is intentionally read-only: a retry must never replace a draft
with an empty or partial result.  The rules in this module are deliberately
framework-free so they can be unit tested without a database or Flask app.
"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "gbraid",
    "wbraid",
    "mc_cid",
    "mc_eid",
    "yclid",
    "msclkid",
    "igshid",
}

RECIPE_SCALAR_FIELDS = {
    "name",
    "description",
    "time",
    "cook_time",
    "prep_time",
    "yields",
    "source",
    "photo",
}
TIME_FIELDS = {"time", "cook_time", "prep_time", "yields"}

_LIST_PREFIX_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?"
    r"(?:\d+\s*[.)、]|[•·▪◦\-*+]|\[[ xX]\])\s*"
)
_TRAILING_PUNCTUATION_RE = re.compile(r"[\s.,;:!?。，；：！？、]+$")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_scrape_url(url: str | None) -> str:
    """Return a stable identity for the same recipe page.

    The original URL is retained for display/source metadata.  This normalized
    form is only used to associate retries with the same scrape draft.
    """
    value = (url or "").strip()
    if not value:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "http://" + value

    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        host = f"{host}:{port}"

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")

    query_pairs: list[tuple[str, str]] = []
    for key, item_value in parse_qsl(parsed.query, keep_blank_values=True):
        lower_key = key.lower()
        if lower_key.startswith("utm_") or lower_key in TRACKING_QUERY_KEYS:
            continue
        query_pairs.append((key, item_value))
    query_pairs.sort(key=lambda pair: (pair[0], pair[1]))

    return urlunsplit(
        (scheme, host, path, urlencode(query_pairs), "")  # fragment is ignored
    )


def scrape_url_fingerprint(url: str | None) -> str:
    return hashlib.sha256(normalize_scrape_url(url).encode("utf-8")).hexdigest()


def _is_blank_value(field: str, value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    if field in TIME_FIELDS:
        return not value
    return False


def _step_line_key(line: str) -> str:
    without_marker = _LIST_PREFIX_RE.sub("", line.strip())
    normalized = _WHITESPACE_RE.sub(" ", without_marker).strip().lower()
    return _TRAILING_PUNCTUATION_RE.sub("", normalized)


def _lines_are_duplicate(left: str, right: str) -> bool:
    left_key = _step_line_key(left)
    right_key = _step_line_key(right)
    if not left_key or not right_key:
        return False
    if left_key == right_key:
        return True
    # User-edited steps may differ slightly from a fresh scrape.  A high
    # similarity threshold prevents appending the same instruction twice.
    if len(left_key) >= 12 and len(right_key) >= 12:
        return SequenceMatcher(None, left_key, right_key).ratio() >= 0.86
    return False


def merge_step_text(existing: str | None, incoming: str | None) -> str:
    """Preserve edited instruction text while adding newly found steps."""
    existing_text = (existing or "").strip()
    incoming_text = (incoming or "").strip()
    if not existing_text:
        return incoming_text
    if not incoming_text:
        return existing_text

    merged_lines = [line for line in existing_text.splitlines() if line.strip()]
    for raw_line in incoming_text.splitlines():
        line = raw_line.strip()
        if not line or _step_line_key(line) == "":
            continue
        if any(_lines_are_duplicate(line, old_line) for old_line in merged_lines):
            continue
        merged_lines.append(line)
    return "\n".join(merged_lines).strip()


def _normalize_tag_name(tag: Any) -> str:
    if isinstance(tag, str):
        return tag.strip()
    if isinstance(tag, dict):
        return str(tag.get("name") or "").strip()
    return ""


def merge_tags(existing: Any, incoming: Any) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for source in (existing or [], incoming or []):
        if not isinstance(source, list):
            continue
        for tag in source:
            name = _normalize_tag_name(tag)
            key = name.lower()
            if name and key not in seen:
                seen.add(key)
                tags.append(name[:128])
    return tags


def merge_recipe_data(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
    edited_fields: set[str | None] | list[str] | None = None,
    *,
    confirm_steps: bool = False,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Merge two recipe dictionaries without letting blank retry data win."""
    current = deepcopy(existing or {})
    fresh = deepcopy(incoming or {})
    protected = {str(field) for field in (edited_fields or []) if field}
    if confirm_steps:
        protected.add("description")

    merged = dict(current)
    preserved: list[str] = []
    filled: list[str] = []
    refreshed: list[str] = []

    for field, incoming_value in fresh.items():
        current_value = current.get(field)

        if field == "tags":
            merged["tags"] = merge_tags(current_value, incoming_value)
            continue

        if _is_blank_value(field, incoming_value):
            # A timeout/partial parser must not erase an existing draft value.
            if field not in merged:
                merged[field] = incoming_value
            continue

        if field == "description" and "description" in protected:
            merged[field] = merge_step_text(
                current_value if isinstance(current_value, str) else "",
                incoming_value if isinstance(incoming_value, str) else "",
            )
            preserved.append(field)
            continue

        if field in protected and field in RECIPE_SCALAR_FIELDS:
            if _is_blank_value(field, current_value):
                merged[field] = incoming_value
                filled.append(field)
            else:
                merged[field] = current_value
                preserved.append(field)
            continue

        if _is_blank_value(field, current_value):
            merged[field] = incoming_value
            filled.append(field)
        elif current_value != incoming_value:
            merged[field] = incoming_value
            refreshed.append(field)
        else:
            merged[field] = current_value

    # Fields present only in the old draft (for example user-only metadata)
    # remain part of the mergeable draft.
    for field, value in current.items():
        merged.setdefault(field, deepcopy(value))

    report = {
        "preserved_fields": sorted(set(preserved)),
        "filled_fields": sorted(set(filled)),
        "refreshed_fields": sorted(set(refreshed)),
    }
    return merged, report


def merge_item_entry(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
    *,
    user_edited: bool = False,
) -> dict[str, Any] | None:
    if existing is None:
        return deepcopy(incoming)
    if incoming is None:
        return deepcopy(existing)

    merged = deepcopy(existing)
    for key, incoming_value in incoming.items():
        if key == "id":
            if not merged.get("id") and incoming_value:
                merged["id"] = incoming_value
            continue
        if key in {"name", "description", "optional"} and user_edited:
            if key == "optional" or merged.get(key) not in (None, ""):
                continue
        if _is_blank_value(key if key == "description" else "", incoming_value):
            continue
        merged[key] = deepcopy(incoming_value)
    return merged


def merge_item_maps(
    existing: dict[str, dict[str, Any] | None] | None,
    incoming: dict[str, dict[str, Any] | None] | None,
    edited_item_keys: set[str | None] | list[str] | None = None,
) -> tuple[dict[str, dict[str, Any] | None], dict[str, list[str]]]:
    current: dict[str, dict[str, Any] | None] = deepcopy(existing or {})
    fresh = incoming or {}
    edited_keys = {str(key) for key in (edited_item_keys or []) if key}

    added: list[str] = []
    preserved: list[str] = []
    updated: list[str] = []

    for key, incoming_item in fresh.items():
        if key not in current:
            current[key] = deepcopy(incoming_item)
            added.append(key)
            continue

        user_edited = key in edited_keys
        merged_item = merge_item_entry(
            current[key], incoming_item, user_edited=user_edited
        )
        if user_edited:
            preserved.append(key)
        elif current[key] != merged_item:
            updated.append(key)
        current[key] = merged_item

    # Retry parser changes must not delete ingredient choices already made in
    # the draft.  New keys from a retry are added above.
    report = {
        "added_item_keys": added,
        "preserved_item_keys": preserved,
        "updated_item_keys": updated,
    }
    return current, report


def merge_scrape_payload(
    existing_payload: dict[str, Any] | None,
    incoming_payload: dict[str, Any] | None,
    edited_fields: set[str | None] | list[str] | None = None,
    edited_item_keys: set[str | None] | list[str] | None = None,
    *,
    confirm_steps: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    existing_payload = existing_payload or {}
    incoming_payload = incoming_payload or {}
    merged_recipe, recipe_report = merge_recipe_data(
        existing_payload.get("recipe")
        if isinstance(existing_payload.get("recipe"), dict)
        else {},
        incoming_payload.get("recipe")
        if isinstance(incoming_payload.get("recipe"), dict)
        else {},
        edited_fields,
        confirm_steps=confirm_steps,
    )
    merged_items, items_report = merge_item_maps(
        existing_payload.get("items")
        if isinstance(existing_payload.get("items"), dict)
        else {},
        incoming_payload.get("items")
        if isinstance(incoming_payload.get("items"), dict)
        else {},
        edited_item_keys,
    )
    return (
        {"recipe": merged_recipe, "items": merged_items},
        {"recipe": recipe_report, "items": items_report},
    )
