"""Weekly plan meal-replacement and shopping-quantity sync rules.

Framework-independent domain engine for the
“周计划餐次替换与购物数量同步” workflow.

The module encodes the invariants exercised by the acceptance flow:

1. A weekly plan is scoped by an ISO week key (``2026-W50``) and a
   monotonic per-household/per-week version.
2. Replacing a meal at a date swaps the *plan reference* for that date in a
   single operation (recipe A -> recipe B); the old reference is not left
   hanging on the same date.
3. Shopping quantities derived from plan slots are recomputed from the
   active slot revisions.  Quantities contributed by the old recipe are
   revoked when its slot revision is superseded, while user manually added
   shopping items are a separate, week-independent layer and are always
   preserved.
4. A second device re-reading the sync stream merges only records that
   belong to the same week version lineage.  Records from a previous week
   (e.g. a stale cache left at an overnight week boundary) are kept as
   history but are never merged into the current week's shopping view.

Only the Python standard library is used so the rules can be unit tested
and run by ``scripts/run_weekly_plan_replacement_flow.py`` without the full
Flask dependency tree.  The Flask planner endpoint in
``app/controller/planner/planner_controller.py`` uses the same week helpers
and replacement semantics.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo


DEFAULT_TIMEZONE = "Asia/Shanghai"

WEEK_KEY_RE = re.compile(r"^(\d{4})-W(\d{2})$")

# ---------------------------------------------------------------------------
# Week versioning
# ---------------------------------------------------------------------------


def iso_week_key(day: date) -> str:
    """Return the ISO-8601 week key for ``day``, e.g. ``2026-W50``."""
    iso_year, iso_week, _ = day.isocalendar()
    return f"{iso_year:04d}-W{iso_week:02d}"


def parse_week_key(week_key: str) -> tuple[int, int]:
    match = WEEK_KEY_RE.match(week_key)
    if not match:
        raise ValueError(f"invalid week key: {week_key!r}")
    return int(match.group(1)), int(match.group(2))


def week_monday(week_key: str) -> date:
    """Return the Monday (first day) of the ISO week ``week_key``."""
    year, week = parse_week_key(week_key)
    return date.fromisocalendar(year, week, 1)


def week_range(week_key: str) -> tuple[date, date]:
    """Return ``(monday, sunday)`` local dates for ``week_key``."""
    monday = week_monday(week_key)
    return monday, monday + timedelta(days=6)


def week_key_for_instant(
    value: datetime | str | int | float | None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> str:
    """Resolve the local ISO week key for an instant in ``tz_name``.

    Accepts timezone-aware ``datetime`` objects, ISO-8601 strings
    (including trailing ``Z``) and epoch milliseconds.  Naive datetimes are
    interpreted in ``tz_name``.
    """
    tz = ZoneInfo(tz_name)
    if value is None:
        moment = datetime.now(tz)
    elif isinstance(value, datetime):
        moment = value
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=tz)
        else:
            moment = moment.astimezone(tz)
    elif isinstance(value, (int, float)):
        moment = datetime.fromtimestamp(value / 1000 if value > 10_000_000_000 else value, tz=timezone.utc).astimezone(tz)
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=tz)
        moment = parsed.astimezone(tz)
    return iso_week_key(moment.date())


def current_week_key(tz_name: str = DEFAULT_TIMEZONE, now: datetime | None = None) -> str:
    if now is None:
        now = datetime.now(ZoneInfo(tz_name))
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo(tz_name))
    return iso_week_key(now.astimezone(ZoneInfo(tz_name)).date())


# ---------------------------------------------------------------------------
# Quantity parsing / merging (compatible with app.util.description_merger)
# ---------------------------------------------------------------------------

_FRACTION_MAP = {
    "¼": "0.25", "½": "0.5", "¾": "0.75",
    "⅐": "0.142857142857", "⅑": "0.111111111111", "⅒": "0.1",
    "⅓": "0.333333333333", "⅔": "0.666666666667",
    "⅕": "0.2", "⅖": "0.4", "⅗": "0.6", "⅘": "0.8",
    "⅙": "0.166666666667", "⅚": "0.833333333333",
    "⅛": "0.125", "⅜": "0.375", "⅝": "0.625", "⅞": "0.875",
}

# Canonical merge unit -> (base unit, factor to base).  Weight base is g,
# volume base is ml, everything else is its own count/text unit.
_SI_UNITS: dict[str, tuple[str, Decimal]] = {
    "mg": ("g", Decimal("0.001")),
    "milligram": ("g", Decimal("0.001")),
    "milligrams": ("g", Decimal("0.001")),
    "g": ("g", Decimal("1")),
    "gram": ("g", Decimal("1")),
    "grams": ("g", Decimal("1")),
    "克": ("g", Decimal("1")),
    "kg": ("g", Decimal("1000")),
    "kilogram": ("g", Decimal("1000")),
    "kilograms": ("g", Decimal("1000")),
    "千克": ("g", Decimal("1000")),
    "公斤": ("g", Decimal("1000")),
    "ml": ("ml", Decimal("1")),
    "milliliter": ("ml", Decimal("1")),
    "millilitre": ("ml", Decimal("1")),
    "milliliters": ("ml", Decimal("1")),
    "millilitres": ("ml", Decimal("1")),
    "毫升": ("ml", Decimal("1")),
    "l": ("ml", Decimal("1000")),
    "liter": ("ml", Decimal("1000")),
    "litre": ("ml", Decimal("1000")),
    "liters": ("ml", Decimal("1000")),
    "litres": ("ml", Decimal("1000")),
    "升": ("ml", Decimal("1000")),
    "x": ("", Decimal("1")),
}

_NUMBER_RE = re.compile(r"^\s*(?P<num>\d+(?:[.,]\d+)?|\.\d+)?\s*(?P<unit>.*?)\s*$")
_DECIMAL_CLEAN_RE = re.compile(r"(\d+),(\d{1,2})(?!\d)")
_FRACTION_RE = re.compile(r"(\d+)/(\d+)")


def clean_quantity_text(text: str) -> str:
    """Normalise unicode fractions, ``a/b`` and comma decimals."""
    for char, replacement in _FRACTION_MAP.items():
        text = text.replace(char, replacement)
    text = _FRACTION_RE.sub(
        lambda m: str(Decimal(m.group(1)) / Decimal(m.group(2))), text
    )
    text = _DECIMAL_CLEAN_RE.sub(lambda m: m.group(1) + "." + m.group(2), text)
    return text.strip()


@dataclass(frozen=True)
class Quantity:
    """A parsed quantity in canonical base units."""

    amount: Decimal  # in ``merge_unit``
    merge_unit: str  # "g", "ml" or a count/text unit key ("个", "TL", ...)
    display_unit: str  # unit token to render (from the originating line)
    kind: str  # "weight" | "volume" | "count" | "text"

    def to_struct(self) -> dict[str, str]:
        return {
            "amount": format_decimal(self.amount),
            "unit": self.display_unit,
            "merge_unit": self.merge_unit,
            "kind": self.kind,
        }


def format_decimal(value: Decimal) -> str:
    """Render a Decimal without trailing zeros (``400`` not ``400.000``)."""
    text = format(value.quantize(Decimal("0.000001")), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def parse_quantity(description: str) -> Quantity | None:
    """Parse a single quantity description such as ``"200 g"`` or ``"4 个"``.

    Returns ``None`` for empty input.  Text-only descriptions such as
    ``"Gouda"`` are treated as one unit-count, matching the stock merger.
    """
    if description is None:
        return None
    raw = clean_quantity_text(str(description))
    if not raw:
        return None
    match = _NUMBER_RE.match(raw)
    number_text = (match.group("num") or "").replace(",", ".") if match else ""
    unit_text = (match.group("unit") or "").strip() if match else raw

    if number_text:
        try:
            amount = Decimal(number_text)
        except InvalidOperation:
            amount = Decimal(1)
    else:
        amount = Decimal(1)

    unit_key = unit_text.lower().strip() if unit_text else ""
    if unit_key in _SI_UNITS:
        base_unit, factor = _SI_UNITS[unit_key]
        canonical = amount * factor
        if base_unit == "g":
            return Quantity(canonical, "g", unit_text or "g", "weight")
        if base_unit == "ml":
            return Quantity(canonical, "ml", unit_text or "ml", "volume")
        return Quantity(canonical, "", unit_text or "x", "count")

    if not unit_text:
        # Bare number: count of the item.
        return Quantity(amount, "", "", "count")

    # Free-text / count unit (个, 瓶, TL, ...): equal keys sum together.
    return Quantity(amount, unit_key, unit_text, "count")


def render_quantity(qty: Quantity) -> str:
    """Render a merged quantity using the same simplification rules as
    ``app.util.description_merger`` (g->kg, ml->L, mg for tiny weights)."""
    amount = qty.amount
    unit = qty.display_unit
    if qty.merge_unit == "g":
        if amount >= Decimal(1000) and amount % Decimal(1000) == 0:
            return f"{format_decimal(amount / Decimal(1000))} kg"
        if Decimal(0) < amount < Decimal(1) and (amount * Decimal(1000)) == int(amount * 1000):
            return f"{int(amount * 1000)} mg"
        shown = format_decimal(amount)
        return f"{shown} g" if not unit or unit.lower() in {"g", "gram", "grams", "克"} else f"{shown} {unit}"
    if qty.merge_unit == "ml":
        if amount >= Decimal(1000) and amount % Decimal(1000) == 0:
            return f"{format_decimal(amount / Decimal(1000))} L"
        shown = format_decimal(amount)
        return f"{shown} ml" if not unit or unit.lower() in {"ml", "milliliter", "millilitre", "milliliters", "millilitres", "毫升"} else f"{shown} {unit}"
    shown = format_decimal(amount)
    return f"{shown} {unit}".strip() if unit else shown


def merge_quantities(base: Quantity | None, added: Quantity | None) -> Quantity | None:
    """Sum two quantities when they share a canonical unit; otherwise return
    ``None`` to signal that the parts must be kept separately."""
    if base is None:
        return added
    if added is None:
        return base
    if base.merge_unit == added.merge_unit:
        # Preserve the base display unit (e.g. "TL" stays "TL").
        return Quantity(
            base.amount + added.amount,
            base.merge_unit,
            base.display_unit or added.display_unit,
            base.kind,
        )
    return None


def merge_descriptions(description: str, added: str) -> str:
    """Merge two shopping-list descriptions with quantity addition.

    This is the framework-independent counterpart of
    :func:`app.util.description_merger.merge` used by the backend
    ``/shoppinglist/<id>/recipeitems`` endpoint.
    """
    left = _split_parts(description)
    right = _split_parts(added)
    merged: list[Quantity] = list(left)
    for qty in right:
        target_index = next(
            (i for i, existing in enumerate(merged) if existing.merge_unit == qty.merge_unit),
            None,
        )
        if target_index is None:
            merged.append(qty)
        else:
            merged[target_index] = merge_quantities(merged[target_index], qty)  # type: ignore[assignment]
    return ", ".join(render_quantity(q) for q in merged if q is not None)


def _split_parts(description: str) -> list[Quantity]:
    if not description:
        return []
    parts: list[Quantity] = []
    for raw_part in re.split(r",\s*", str(description)):
        qty = parse_quantity(raw_part)
        if qty is not None:
            parts.append(qty)
    return parts


# ---------------------------------------------------------------------------
# Domain data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IngredientSeed:
    item_id: int
    name: str
    description: str


@dataclass(frozen=True)
class RecipeSeed:
    id: int
    name: str
    ingredients: tuple[IngredientSeed, ...]
    yields: int | None = None


@dataclass
class LineView:
    item_id: int
    name: str
    description: str
    amount: str | None
    unit: str | None
    sources: list[str] = field(default_factory=list)
    week_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name": self.name,
            "description": self.description,
            "amount": self.amount,
            "unit": self.unit,
            "sources": list(self.sources),
            "week_key": self.week_key,
        }


# ---------------------------------------------------------------------------
# SQLite-backed sync store (server side + evidence database)
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS household_state (
    household_id INTEGER PRIMARY KEY,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    default_shoppinglist_id INTEGER
);
CREATE TABLE IF NOT EXISTS recipe (
    id INTEGER NOT NULL,
    household_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    yields INTEGER,
    PRIMARY KEY (household_id, id)
);
CREATE TABLE IF NOT EXISTS recipe_ingredient (
    household_id INTEGER NOT NULL,
    recipe_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (household_id, recipe_id, item_id)
);
CREATE TABLE IF NOT EXISTS plan_slot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    cooking_date TEXT NOT NULL,
    week_key TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    recipe_name TEXT NOT NULL,
    yields INTEGER,
    slot_revision INTEGER NOT NULL DEFAULT 1,
    replaced_from_recipe_id INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (household_id, cooking_date)
);
CREATE TABLE IF NOT EXISTS slot_ingredient (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    cooking_date TEXT NOT NULL,
    week_key TEXT NOT NULL,
    slot_revision INTEGER NOT NULL,
    recipe_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    item_name TEXT NOT NULL,
    description TEXT NOT NULL,
    amount TEXT,
    unit TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_slot_ingredient_active
    ON slot_ingredient(household_id, week_key, cooking_date, slot_revision);
CREATE TABLE IF NOT EXISTS week_state (
    household_id INTEGER NOT NULL,
    week_key TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (household_id, week_key)
);
CREATE TABLE IF NOT EXISTS manual_item_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    shoppinglist_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    item_name TEXT NOT NULL,
    description TEXT NOT NULL,
    amount TEXT,
    unit TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    week_key TEXT,
    action TEXT NOT NULL,
    actor TEXT,
    before_json TEXT,
    after_json TEXT,
    created_at TEXT NOT NULL
);
"""


def now_iso(moment: datetime | None = None, tz_name: str = DEFAULT_TIMEZONE) -> str:
    if moment is None:
        moment = datetime.now(ZoneInfo(tz_name))
    elif moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(tz_name))
    return moment.astimezone(ZoneInfo(tz_name)).isoformat(timespec="seconds")


class WeeklyPlanSyncStore:
    """Server-side weekly plan / shopping quantity store.

    The schema mirrors the production domain: plan slots are date-keyed
    references to recipes with an explicit revision; every slot revision
    stores an immutable snapshot of its ingredient quantities; manual
    shopping events live in a separate, week-independent layer.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    # -- setup -----------------------------------------------------------

    def init_household(
        self,
        household_id: int,
        *,
        name: str = "家庭",
        timezone: str = DEFAULT_TIMEZONE,
        shoppinglist_id: int = 1,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO household_state(household_id, timezone, default_shoppinglist_id)"
            " VALUES (?, ?, ?)",
            (household_id, timezone, shoppinglist_id),
        )
        self.conn.commit()

    def seed_recipe(self, household_id: int, recipe: RecipeSeed) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO recipe(id, household_id, name, yields) VALUES (?, ?, ?, ?)",
            (recipe.id, household_id, recipe.name, recipe.yields),
        )
        for ing in recipe.ingredients:
            qty = parse_quantity(ing.description)
            self.conn.execute(
                "INSERT OR REPLACE INTO recipe_ingredient"
                "(household_id, recipe_id, item_id, name, description) VALUES (?, ?, ?, ?, ?)",
                (household_id, recipe.id, ing.item_id, ing.name, ing.description),
            )
        self.conn.commit()

    def _recipe_ingredients(self, household_id: int, recipe_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT item_id, name, description FROM recipe_ingredient"
                " WHERE household_id = ? AND recipe_id = ? ORDER BY item_id",
                (household_id, recipe_id),
            )
        )

    def _bump_week_version(self, household_id: int, week_key: str, at: str) -> int:
        row = self.conn.execute(
            "SELECT version FROM week_state WHERE household_id = ? AND week_key = ?",
            (household_id, week_key),
        ).fetchone()
        version = (row["version"] if row else 0) + 1
        self.conn.execute(
            "INSERT INTO week_state(household_id, week_key, version, updated_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT(household_id, week_key)"
            " DO UPDATE SET version = excluded.version, updated_at = excluded.updated_at",
            (household_id, week_key, version, at),
        )
        return version

    def week_version(self, household_id: int, week_key: str) -> int:
        row = self.conn.execute(
            "SELECT version FROM week_state WHERE household_id = ? AND week_key = ?",
            (household_id, week_key),
        ).fetchone()
        return int(row["version"]) if row else 0

    def _write_contribution_snapshot(
        self,
        household_id: int,
        cooking_date: date,
        week_key: str,
        revision: int,
        recipe_id: int,
        at: str,
    ) -> list[dict[str, Any]]:
        rows = self._recipe_ingredients(household_id, recipe_id)
        contributions: list[dict[str, Any]] = []
        for row in rows:
            qty = parse_quantity(row["description"])
            amount = format_decimal(qty.amount) if qty else None
            unit = qty.display_unit if qty else None
            self.conn.execute(
                "INSERT INTO slot_ingredient"
                "(household_id, cooking_date, week_key, slot_revision, recipe_id,"
                " item_id, item_name, description, amount, unit, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    household_id, cooking_date.isoformat(), week_key, revision,
                    recipe_id, row["item_id"], row["name"], row["description"],
                    amount, unit, at,
                ),
            )
            contributions.append(
                {
                    "item_id": row["item_id"],
                    "name": row["name"],
                    "description": row["description"],
                    "amount": amount,
                    "unit": unit,
                    "recipe_id": recipe_id,
                    "slot_revision": revision,
                }
            )
        return contributions

    def _audit(
        self,
        household_id: int,
        action: str,
        actor: str,
        at: str,
        week_key: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
    ) -> int:
        import json

        cur = self.conn.execute(
            "INSERT INTO sync_audit(household_id, week_key, action, actor, before_json, after_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                household_id, week_key, action, actor,
                json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
                json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
                at,
            ),
        )
        return int(cur.lastrowid)

    # -- planner operations ---------------------------------------------

    def create_slot(
        self,
        household_id: int,
        cooking_date: date,
        recipe_id: int,
        *,
        actor: str = "phone-1",
        at: datetime | None = None,
        yields: int | None = None,
    ) -> dict[str, Any]:
        """Add a plan reference for ``cooking_date`` (first revision)."""
        moment = at or datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
        at_text = now_iso(moment)
        week_key = iso_week_key(cooking_date)
        recipe = self.conn.execute(
            "SELECT name, yields FROM recipe WHERE household_id = ? AND id = ?",
            (household_id, recipe_id),
        ).fetchone()
        if recipe is None:
            raise NotFoundError(f"recipe {recipe_id} not found in household {household_id}")
        existing = self.conn.execute(
            "SELECT id FROM plan_slot WHERE household_id = ? AND cooking_date = ?",
            (household_id, cooking_date.isoformat()),
        ).fetchone()
        if existing:
            raise SlotConflictError(
                f"slot for {cooking_date} already exists; use replace_slot"
            )
        self.conn.execute(
            "INSERT INTO plan_slot"
            "(household_id, cooking_date, week_key, recipe_id, recipe_name, yields,"
            " slot_revision, replaced_from_recipe_id, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 1, NULL, 'active', ?, ?)",
            (
                household_id, cooking_date.isoformat(), week_key, recipe_id,
                recipe["name"], yields if yields is not None else recipe["yields"],
                at_text, at_text,
            ),
        )
        contributions = self._write_contribution_snapshot(
            household_id, cooking_date, week_key, 1, recipe_id, at_text
        )
        version = self._bump_week_version(household_id, week_key, at_text)
        audit_id = self._audit(
            household_id, "slot_created", actor, at_text, week_key,
            after={"cooking_date": cooking_date.isoformat(), "recipe_id": recipe_id,
                   "slot_revision": 1, "week_version": version},
        )
        self.conn.commit()
        return {
            "cooking_date": cooking_date.isoformat(),
            "week_key": week_key,
            "recipe_id": recipe_id,
            "recipe_name": recipe["name"],
            "slot_revision": 1,
            "week_version": version,
            "contributions": contributions,
            "audit_id": audit_id,
        }

    def replace_slot(
        self,
        household_id: int,
        cooking_date: date,
        new_recipe_id: int,
        *,
        actor: str = "phone-1",
        at: datetime | None = None,
        yields: int | None = None,
    ) -> dict[str, Any]:
        """Atomically replace the plan reference at ``cooking_date``.

        The date-keyed slot keeps its identity but its ``recipe_id`` reference
        is swapped from the old recipe to the new one and the slot revision
        is bumped.  The old revision's ingredient snapshot is retained for
        audit/history but no longer contributes to the active shopping view,
        so the old recipe's quantities are revoked while every other slot
        and every manual item is untouched.
        """
        moment = at or datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
        at_text = now_iso(moment)
        week_key = iso_week_key(cooking_date)

        slot = self.conn.execute(
            "SELECT * FROM plan_slot WHERE household_id = ? AND cooking_date = ?",
            (household_id, cooking_date.isoformat()),
        ).fetchone()
        if slot is None:
            raise NotFoundError(
                f"no plan slot at {cooking_date.isoformat()} for household {household_id}"
            )
        new_recipe = self.conn.execute(
            "SELECT name, yields FROM recipe WHERE household_id = ? AND id = ?",
            (household_id, new_recipe_id),
        ).fetchone()
        if new_recipe is None:
            raise NotFoundError(
                f"new recipe {new_recipe_id} not found in household {household_id}"
            )

        old_recipe_id = int(slot["recipe_id"])
        old_revision = int(slot["slot_revision"])
        new_revision = old_revision + 1
        old_contributions = [
            dict(r)
            for r in self.conn.execute(
                "SELECT item_id, item_name, description, amount, unit, recipe_id,"
                " slot_revision FROM slot_ingredient"
                " WHERE household_id = ? AND cooking_date = ? AND slot_revision = ?",
                (household_id, cooking_date.isoformat(), old_revision),
            ).fetchall()
        ]

        # Single logical transaction: swap the reference, then snapshot the
        # new recipe's quantities at the new revision.
        self.conn.execute(
            "UPDATE plan_slot SET recipe_id = ?, recipe_name = ?, yields = ?,"
            " slot_revision = ?, replaced_from_recipe_id = ?, status = 'active',"
            " updated_at = ? WHERE id = ?",
            (
                new_recipe_id, new_recipe["name"],
                yields if yields is not None else new_recipe["yields"],
                new_revision, old_recipe_id, at_text, slot["id"],
            ),
        )
        new_contributions = self._write_contribution_snapshot(
            household_id, cooking_date, week_key, new_revision, new_recipe_id, at_text
        )
        version = self._bump_week_version(household_id, week_key, at_text)
        audit_id = self._audit(
            household_id, "meal_replaced", actor, at_text, week_key,
            before={
                "cooking_date": cooking_date.isoformat(),
                "recipe_id": old_recipe_id,
                "recipe_name": slot["recipe_name"],
                "slot_revision": old_revision,
                "contributions": old_contributions,
            },
            after={
                "cooking_date": cooking_date.isoformat(),
                "recipe_id": new_recipe_id,
                "recipe_name": new_recipe["name"],
                "slot_revision": new_revision,
                "replaced_from_recipe_id": old_recipe_id,
                "week_version": version,
                "contributions": new_contributions,
            },
        )
        self.conn.commit()
        return {
            "cooking_date": cooking_date.isoformat(),
            "week_key": week_key,
            "old_recipe_id": old_recipe_id,
            "old_recipe_name": slot["recipe_name"],
            "new_recipe_id": new_recipe_id,
            "new_recipe_name": new_recipe["name"],
            "old_slot_revision": old_revision,
            "slot_revision": new_revision,
            "week_version": version,
            "old_contributions": old_contributions,
            "new_contributions": new_contributions,
            "audit_id": audit_id,
        }

    # -- manual shopping items ------------------------------------------

    def add_manual_item(
        self,
        household_id: int,
        shoppinglist_id: int,
        item_id: int,
        name: str,
        description: str,
        *,
        created_by: str = "phone-1",
        at: datetime | None = None,
    ) -> dict[str, Any]:
        moment = at or datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
        at_text = now_iso(moment)
        qty = parse_quantity(description)
        self.conn.execute(
            "INSERT INTO manual_item_event"
            "(household_id, shoppinglist_id, item_id, item_name, description,"
            " amount, unit, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                household_id, shoppinglist_id, item_id, name, description,
                format_decimal(qty.amount) if qty else None,
                qty.display_unit if qty else None,
                created_by, at_text,
            ),
        )
        audit_id = self._audit(
            household_id, "manual_item_added", created_by, at_text, None,
            after={"shoppinglist_id": shoppinglist_id, "item_id": item_id,
                   "name": name, "description": description},
        )
        self.conn.commit()
        return {"item_id": item_id, "name": name, "description": description,
                "created_by": created_by, "audit_id": audit_id}

    # -- reads (weekly plan page + shopping list) -----------------------

    def plan_page(self, household_id: int, week_key: str) -> dict[str, Any]:
        """Return the weekly-plan-page representation for ``week_key``.

        Each date slot exposes exactly one current plan reference; the
        aggregated ingredient quantities are what the planner's
        “add ingredients” selection screen would compute for the week.
        """
        monday, sunday = week_range(week_key)
        slots = list(
            self.conn.execute(
                "SELECT * FROM plan_slot WHERE household_id = ? AND week_key = ?"
                " AND status = 'active' ORDER BY cooking_date, id",
                (household_id, week_key),
            ).fetchall()
        )
        slot_dicts: list[dict[str, Any]] = []
        plan_lines: list[LineView] = []
        for slot in slots:
            contributions = list(
                self.conn.execute(
                    "SELECT item_id, item_name, description, amount, unit"
                    " FROM slot_ingredient WHERE household_id = ? AND cooking_date = ?"
                    " AND slot_revision = ? ORDER BY item_id",
                    (household_id, slot["cooking_date"], slot["slot_revision"]),
                ).fetchall()
            )
            slot_dicts.append(
                {
                    "cooking_date": slot["cooking_date"],
                    "week_key": slot["week_key"],
                    "recipe_id": slot["recipe_id"],
                    "recipe_name": slot["recipe_name"],
                    "yields": slot["yields"],
                    "slot_revision": slot["slot_revision"],
                    "replaced_from_recipe_id": slot["replaced_from_recipe_id"],
                    "ingredients": [dict(c) for c in contributions],
                }
            )
            for c in contributions:
                qty = parse_quantity(c["description"])
                plan_lines.append(
                    LineView(
                        item_id=c["item_id"], name=c["item_name"],
                        description=c["description"],
                        amount=c["amount"], unit=c["unit"],
                        sources=["plan"], week_key=week_key,
                    )
                )
        aggregated = aggregate_lines(plan_lines, week_key=week_key)
        return {
            "household_id": household_id,
            "week_key": week_key,
            "week_start": monday.isoformat(),
            "week_end": sunday.isoformat(),
            "week_version": self.week_version(household_id, week_key),
            "slots": slot_dicts,
            "plan_items": [line.to_dict() for line in aggregated],
        }

    def manual_items(self, household_id: int, shoppinglist_id: int) -> list[LineView]:
        rows = list(
            self.conn.execute(
                "SELECT item_id, item_name, description, amount, unit"
                " FROM manual_item_event WHERE household_id = ? AND shoppinglist_id = ?"
                " ORDER BY id",
                (household_id, shoppinglist_id),
            ).fetchall()
        )
        return aggregate_lines(
            [
                LineView(r["item_id"], r["item_name"], r["description"],
                         r["amount"], r["unit"], sources=["manual"])
                for r in rows
            ],
        )

    def shopping_list_view(
        self,
        household_id: int,
        shoppinglist_id: int,
        week_key: str,
    ) -> dict[str, Any]:
        """Device-facing shopping list for a week read.

        The visible list is the merge of the week's active plan-derived
        quantities and the persistent manual add-on layer.
        """
        page = self.plan_page(household_id, week_key)
        manual = self.manual_items(household_id, shoppinglist_id)
        combined = merge_line_layers(
            [LineView(**{**line.to_dict(), "sources": ["plan"]}) for line in _lines_from_dicts(page["plan_items"])],
            manual,
            week_key=week_key,
        )
        return {
            "household_id": household_id,
            "shoppinglist_id": shoppinglist_id,
            "week_key": week_key,
            "week_version": page["week_version"],
            "items": [line.to_dict() for line in combined],
        }

    def device_payload(
        self,
        household_id: int,
        shoppinglist_id: int,
        week_key: str,
    ) -> dict[str, Any]:
        """Full read payload a device receives when re-reading."""
        page = self.plan_page(household_id, week_key)
        view = self.shopping_list_view(household_id, shoppinglist_id, week_key)
        return {
            "household_id": household_id,
            "shoppinglist_id": shoppinglist_id,
            "week_key": week_key,
            "week_version": page["week_version"],
            "slots": page["slots"],
            "plan_items": page["plan_items"],
            "manual_items": [line.to_dict() for line in self.manual_items(household_id, shoppinglist_id)],
            "shopping_items": view["items"],
        }

    def audit_events(self, household_id: int) -> list[dict[str, Any]]:
        import json

        rows = self.conn.execute(
            "SELECT * FROM sync_audit WHERE household_id = ? ORDER BY id",
            (household_id,),
        ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            for key in ("before_json", "after_json"):
                if event.get(key):
                    event[key] = json.loads(event[key])
            events.append(event)
        return events


class NotFoundError(RuntimeError):
    pass


class SlotConflictError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Aggregation / layer merging
# ---------------------------------------------------------------------------


def _lines_from_dicts(items: Sequence[dict[str, Any]]) -> list[LineView]:
    return [
        LineView(
            item_id=int(item["item_id"]),
            name=item["name"],
            description=item["description"],
            amount=item.get("amount"),
            unit=item.get("unit"),
            sources=list(item.get("sources", [])),
            week_key=item.get("week_key"),
        )
        for item in items
    ]


def aggregate_lines(lines: Sequence[LineView], week_key: str | None = None) -> list[LineView]:
    """Aggregate quantity lines by item, summing compatible units."""
    by_item: dict[int, LineView] = {}
    for line in lines:
        existing = by_item.get(line.item_id)
        if existing is None:
            by_item[line.item_id] = LineView(
                item_id=line.item_id, name=line.name,
                description=line.description, amount=line.amount, unit=line.unit,
                sources=list(line.sources), week_key=line.week_key or week_key,
            )
            continue
        merged_desc = merge_descriptions(existing.description, line.description)
        qty = parse_quantity(merged_desc)
        existing.description = merged_desc
        if qty is not None:
            existing.amount = format_decimal(qty.amount)
            existing.unit = qty.display_unit
        for source in line.sources:
            if source not in existing.sources:
                existing.sources.append(source)
        if line.week_key and not existing.week_key:
            existing.week_key = line.week_key
    return [by_item[k] for k in sorted(by_item)]


def merge_line_layers(
    plan_lines: Sequence[LineView],
    manual_lines: Sequence[LineView],
    *,
    week_key: str | None = None,
) -> list[LineView]:
    """Merge the week plan layer with the persistent manual layer by item."""
    combined: list[LineView] = []
    for line in plan_lines:
        combined.append(LineView(
            item_id=line.item_id, name=line.name, description=line.description,
            amount=line.amount, unit=line.unit, sources=["plan"], week_key=week_key or line.week_key,
        ))
    for line in manual_lines:
        combined.append(LineView(
            item_id=line.item_id, name=line.name, description=line.description,
            amount=line.amount, unit=line.unit, sources=["manual"], week_key=None,
        ))
    return aggregate_lines(combined, week_key=week_key)


# ---------------------------------------------------------------------------
# Second-device week-version merge
# ---------------------------------------------------------------------------


@dataclass
class PlanRecord:
    """A week-scoped plan quantity record held by a device."""

    week_key: str
    week_version: int
    cooking_date: str
    slot_revision: int
    recipe_id: int
    item_id: int
    item_name: str
    description: str
    amount: str | None = None
    unit: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def records_from_payload(payload: MappingLike) -> list[PlanRecord]:
    records: list[PlanRecord] = []
    for slot in payload.get("slots", []):
        for ing in slot.get("ingredients", []):
            records.append(
                PlanRecord(
                    week_key=payload["week_key"],
                    week_version=int(payload.get("week_version", 1)),
                    cooking_date=slot["cooking_date"],
                    slot_revision=int(slot["slot_revision"]),
                    recipe_id=int(slot["recipe_id"]),
                    item_id=int(ing["item_id"]),
                    item_name=ing.get("name") or ing["item_name"],
                    description=ing["description"],
                    amount=ing.get("amount"),
                    unit=ing.get("unit"),
                )
            )
    return records


#: Typing alias avoiding a hard Mapping import in signatures.
MappingLike = dict[str, Any]


@dataclass
class WeekMergeResult:
    merged_records: list[PlanRecord]
    current_week_key: str
    accepted_week_key: str | None
    accepted_version: int | None
    ignored_other_week_records: int
    ignored_stale_version: bool
    superseded_slot_records: int
    deduped_records: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_week_key": self.current_week_key,
            "accepted_week_key": self.accepted_week_key,
            "accepted_version": self.accepted_version,
            "merged_record_count": len(self.merged_records),
            "merged_records": [r.to_dict() for r in self.merged_records],
            "ignored_other_week_records": self.ignored_other_week_records,
            "ignored_stale_version": self.ignored_stale_version,
            "superseded_slot_records": self.superseded_slot_records,
            "deduped_records": self.deduped_records,
        }


def merge_same_week_records(
    local_records: Sequence[PlanRecord],
    incoming: MappingLike | Sequence[PlanRecord],
    *,
    current_week_key: str,
    known_week_version: int = 0,
) -> WeekMergeResult:
    """Merge a device re-read applying the same-week/same-version rule.

    * Records tagged with a week other than ``current_week_key`` are kept out
      of the current-week merge (they remain available as history).
    * An incoming week payload whose ``week_version`` is older than the
      device's known version for that week is rejected entirely.
    * Within the accepted week, each date slot is represented by its highest
      ``slot_revision`` only, so a replaced meal's old ingredients do not
      survive alongside the new recipe's.
    """
    if isinstance(incoming, dict):
        incoming_week = str(incoming["week_key"])
        incoming_version = int(incoming.get("week_version", 1))
        incoming_records = records_from_payload(incoming)
    else:
        incoming_records = list(incoming)
        incoming_week = incoming_records[0].week_key if incoming_records else current_week_key
        incoming_version = max((r.week_version for r in incoming_records), default=0)

    ignored_other = sum(1 for r in local_records if r.week_key != current_week_key)
    # Local current-week records are carried forward only if their week is the
    # current one; cross-week local cache is excluded from the merge.
    local_current = [r for r in local_records if r.week_key == current_week_key]

    if incoming_week != current_week_key:
        # Re-reading a different week (e.g. explicit history view): do not
        # touch the current-week merge.
        return WeekMergeResult(
            merged_records=local_current,
            current_week_key=current_week_key,
            accepted_week_key=None,
            accepted_version=None,
            ignored_other_week_records=ignored_other + len(incoming_records),
            ignored_stale_version=False,
            superseded_slot_records=0,
        )

    if incoming_version < known_week_version:
        return WeekMergeResult(
            merged_records=local_current,
            current_week_key=current_week_key,
            accepted_week_key=incoming_week,
            accepted_version=incoming_version,
            ignored_other_week_records=ignored_other,
            ignored_stale_version=True,
            superseded_slot_records=0,
        )

    candidates = local_current + [r for r in incoming_records if r.week_key == current_week_key]
    # Resolve each date slot to its highest revision across the local queue
    # and the incoming read.  A meal replacement bumps slot_revision, so the
    # whole old ingredient set of that slot is superseded by the new one.
    max_revision_by_slot: dict[tuple[str, str], int] = {}
    for record in candidates:
        key = (record.week_key, record.cooking_date)
        max_revision_by_slot[key] = max(
            max_revision_by_slot.get(key, 0), record.slot_revision
        )

    kept: list[PlanRecord] = []
    superseded = 0
    for record in candidates:
        key = (record.week_key, record.cooking_date)
        if record.slot_revision < max_revision_by_slot[key]:
            superseded += 1
            continue
        kept.append(record)

    # Repeated reads of the same authoritative snapshot must not duplicate
    # ingredient rows (which would double quantities on aggregation).
    seen: set[tuple[str, str, int, int]] = set()
    merged: list[PlanRecord] = []
    deduped = 0
    for record in sorted(kept, key=lambda r: (r.cooking_date, r.item_id, r.recipe_id)):
        identity = (record.week_key, record.cooking_date, record.slot_revision, record.item_id)
        if identity in seen:
            deduped += 1
            continue
        seen.add(identity)
        merged.append(record)

    return WeekMergeResult(
        merged_records=merged,
        current_week_key=current_week_key,
        accepted_week_key=incoming_week,
        accepted_version=incoming_version,
        ignored_other_week_records=ignored_other,
        ignored_stale_version=False,
        superseded_slot_records=superseded,
        deduped_records=deduped,
    )


def legacy_union_merge(
    record_sets: Sequence[Sequence[PlanRecord]],
) -> list[PlanRecord]:
    """Reproduce the old buggy merge: union every cached week's records and
    sum quantities by item without any week/version scoping."""
    all_records = [r for group in record_sets for r in group]
    return all_records


def records_to_shopping_lines(records: Sequence[PlanRecord]) -> list[LineView]:
    """Aggregate week-scoped plan records into shopping list lines."""
    lines = [
        LineView(
            item_id=r.item_id, name=r.item_name, description=r.description,
            amount=r.amount, unit=r.unit, sources=["plan"], week_key=r.week_key,
        )
        for r in records
    ]
    return aggregate_lines(lines)


def render_shopping_list_from_records(
    records: Sequence[PlanRecord],
    manual_lines: Sequence[LineView] = (),
    *,
    week_key: str | None = None,
) -> list[LineView]:
    plan_lines = records_to_shopping_lines(records)
    return merge_line_layers(plan_lines, list(manual_lines), week_key=week_key)


# ---------------------------------------------------------------------------
# Second device client (local cache + re-read behaviour)
# ---------------------------------------------------------------------------


class DeviceClient:
    """Simulates the local state of the second phone.

    The phone keeps versioned week snapshots and applies the same-week merge
    rule on every re-read.  A separate ``pending_records`` list models records
    left in the local sync queue/cache across an overnight week boundary.
    """

    def __init__(self, device_id: str):
        self.device_id = device_id
        self.week_versions: dict[str, int] = {}
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.current_week_key: str | None = None
        self.merged_records: list[PlanRecord] = []
        self.manual_items: list[LineView] = []
        self.merge_diagnostics: list[dict[str, Any]] = []

    def set_current_week(self, week_key: str) -> None:
        self.current_week_key = week_key

    def seed_pending_records(self, records: Sequence[PlanRecord]) -> None:
        """Seed the local queue with records from an earlier sync."""
        self.merged_records = list(records)
        for record in records:
            self.week_versions[record.week_key] = max(
                self.week_versions.get(record.week_key, 0), record.week_version
            )

    def pull(
        self,
        store: WeeklyPlanSyncStore,
        household_id: int,
        shoppinglist_id: int,
        week_key: str,
        *,
        current_week_key: str | None = None,
    ) -> WeekMergeResult:
        payload = store.device_payload(household_id, shoppinglist_id, week_key)
        self.snapshots[week_key] = payload
        self.manual_items = _lines_from_dicts(payload["manual_items"])

        active_week = current_week_key or self.current_week_key or week_key
        self.current_week_key = active_week
        result = merge_same_week_records(
            self.merged_records,
            payload,
            current_week_key=active_week,
            known_week_version=self.week_versions.get(week_key, 0)
            if week_key == active_week else 0,
        )
        self.merge_diagnostics.append(result.to_dict())

        if result.accepted_week_key == week_key and not result.ignored_stale_version:
            self.week_versions[week_key] = int(payload["week_version"])
            if week_key == active_week:
                self.merged_records = result.merged_records
        elif result.ignored_stale_version:
            # Keep the newer local state; record the rejection.
            pass
        return result

    def shopping_list(self, week_key: str | None = None) -> list[LineView]:
        target = week_key or self.current_week_key
        if target is None:
            return render_shopping_list_from_records(self.merged_records, self.manual_items)
        week_records = [r for r in self.merged_records if r.week_key == target]
        return render_shopping_list_from_records(week_records, self.manual_items, week_key=target)

    def planner_page(self, week_key: str) -> dict[str, Any] | None:
        return self.snapshots.get(week_key)


def line_index(lines: Sequence[LineView]) -> dict[str, LineView]:
    return {line.name: line for line in lines}


def assert_expected(checks: list[tuple[str, bool, str]], name: str, ok: bool, detail: str) -> bool:
    checks.append((name, bool(ok), detail))
    return bool(ok)
