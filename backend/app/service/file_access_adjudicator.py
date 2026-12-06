"""Pure access adjudication for files with multiple family references.

A kitchen attachment can be referenced by more than one household object (for
example a household/shopping entry and a recipe).  Authorization must be based
on the references that currently exist and the current household membership
version, never on a stale relationship or on the user who uploaded the file.

The decision functions in this module intentionally do not import Flask or
SQLAlchemy so the permission matrix can be unit-tested without the full web
application stack.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any


class FileReferenceKind(str, Enum):
    HOUSEHOLD = "household"
    RECIPE = "recipe"
    EXPENSE = "expense"
    PROFILE = "profile"


class RecipeShareVisibility(str, Enum):
    PRIVATE = "private"
    LINK = "link"
    PUBLIC = "public"


PUBLIC_RECIPE_VISIBILITIES = {
    RecipeShareVisibility.LINK.value,
    RecipeShareVisibility.PUBLIC.value,
}


@dataclass(frozen=True)
class FileReference:
    """One current foreign-key reference to a :class:`app.models.File`."""

    kind: FileReferenceKind
    household_id: int | None = None
    entry_id: int | None = None
    visibility: Any = None


@dataclass(frozen=True)
class AccessVerdict:
    allowed: bool
    reason: str = ""


def _visibility_name(visibility: Any) -> str | None:
    if visibility is None:
        return None
    name = getattr(visibility, "name", None)
    if isinstance(name, str):
        return name.lower()
    return str(visibility).rsplit(".", 1)[-1].lower()


def adjudicate_file_access(
    *,
    authenticated: bool,
    is_server_admin: bool = False,
    is_creator: bool = False,
    references: Sequence[FileReference],
    member_household_ids: Collection[int] = (),
    member_admin_household_ids: Collection[int] = (),
    explicit_household_id: int | None = None,
    requires_admin: bool = False,
) -> AccessVerdict:
    """Return whether the current request may read the referenced file.

    The rule is reference-based and union-based: a file is readable when at
    least one *currently valid* reference grants access.  Family references are
    checked against the membership rows present at request time.  Upload
    ownership alone only keeps an unreferenced upload usable by its creator.
    """

    if not references:
        if authenticated and is_creator:
            return AccessVerdict(True, "creator access to unreferenced upload")
        return AccessVerdict(False, "file is not referenced by an accessible entry")

    # Profile pictures are part of the authenticated directory data.
    if authenticated and any(
        reference.kind == FileReferenceKind.PROFILE for reference in references
    ):
        return AccessVerdict(True, "profile picture is visible to authenticated users")

    # A non-private recipe share remains public until its visibility changes or
    # the recipe reference is removed.  This deliberately does not depend on
    # the caller's household membership.
    if any(
        reference.kind == FileReferenceKind.RECIPE
        and _visibility_name(reference.visibility) in PUBLIC_RECIPE_VISIBILITIES
        for reference in references
    ):
        return AccessVerdict(True, "valid public or link recipe share")

    household_ids = {
        reference.household_id
        for reference in references
        if reference.household_id is not None
    }
    if explicit_household_id is not None:
        household_ids.add(explicit_household_id)

    if not household_ids:
        return AccessVerdict(
            False, "file references are not tied to an accessible household"
        )

    if is_server_admin:
        return AccessVerdict(True, "server administrator")

    if not authenticated:
        return AccessVerdict(False, "authentication required")

    if requires_admin:
        if any(
            household_id in member_admin_household_ids for household_id in household_ids
        ):
            return AccessVerdict(True, "household administrator or owner")
        return AccessVerdict(False, "household administrator or owner required")

    if any(household_id in member_household_ids for household_id in household_ids):
        return AccessVerdict(True, "active household membership")

    return AccessVerdict(
        False, "current user is not an active member of a referenced household"
    )
