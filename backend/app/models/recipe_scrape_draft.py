from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from app import db
from app.helpers import DbModelAuthorizeMixin

Model = db.Model
if TYPE_CHECKING:
    from app.models import Household, Recipe


def _loads_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class RecipeScrapeDraft(Model, DbModelAuthorizeMixin):
    """A mergeable, user-editable scrape result for one recipe URL."""

    __tablename__ = "recipe_scrape_draft"
    __table_args__ = (
        UniqueConstraint(
            "household_id",
            "url_fingerprint",
            name="uq_recipe_scrape_draft_household_url",
        ),
    )

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)

    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=False, index=True
    )
    url: Mapped[str] = db.Column(db.String(2048), nullable=False)
    normalized_url: Mapped[str] = db.Column(db.String(2048), nullable=False)
    url_fingerprint: Mapped[str] = db.Column(db.String(64), nullable=False, index=True)

    # draft -> scraping -> ready -> converted; failed attempts remain drafts.
    status: Mapped[str] = db.Column(db.String(32), nullable=False, default="draft")
    root_request_id: Mapped[str | None] = db.Column(db.String(64), index=True)
    last_request_id: Mapped[str | None] = db.Column(db.String(64), index=True)
    attempt_count: Mapped[int] = db.Column(
        db.Integer, nullable=False, default=0, server_default="0"
    )

    # Stored as JSON text so the model works on SQLite and PostgreSQL without
    # requiring a database-specific JSON type in every migration path.
    recipe_data: Mapped[str] = db.Column(db.Text, nullable=False, default="{}")
    items_data: Mapped[str] = db.Column(db.Text, nullable=False, default="{}")
    user_fields: Mapped[str] = db.Column(db.Text, nullable=False, default="[]")
    edited_item_keys: Mapped[str] = db.Column(db.Text, nullable=False, default="[]")
    confirm_steps: Mapped[bool] = db.Column(
        db.Boolean, nullable=False, default=False, server_default="0"
    )

    recipe_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("recipe.id"), nullable=True, index=True
    )
    error: Mapped[str | None] = db.Column(db.Text)

    household: Mapped[Household] = cast(
        Mapped["Household"], db.relationship("Household", uselist=False)
    )
    recipe: Mapped[Recipe | None] = cast(
        Mapped["Recipe | None"],
        db.relationship("Recipe", foreign_keys=[recipe_id], lazy="selectin"),
    )
    requests: Mapped[list[RecipeScrapeRequest]] = cast(
        Mapped[list["RecipeScrapeRequest"]],
        db.relationship(
            "RecipeScrapeRequest",
            back_populates="draft",
            cascade="all, delete-orphan",
            order_by="RecipeScrapeRequest.id",
        ),
    )

    def recipe_payload(self) -> dict[str, Any]:
        value = _loads_json(self.recipe_data, {})
        return value if isinstance(value, dict) else {}

    def items_payload(self) -> dict[str, Any]:
        value = _loads_json(self.items_data, {})
        return value if isinstance(value, dict) else {}

    def user_field_list(self) -> list[str]:
        value = _loads_json(self.user_fields, [])
        return (
            [str(item) for item in value if isinstance(item, str)]
            if isinstance(value, list)
            else []
        )

    def edited_item_key_list(self) -> list[str]:
        value = _loads_json(self.edited_item_keys, [])
        return (
            [str(item) for item in value if isinstance(item, str)]
            if isinstance(value, list)
            else []
        )

    def set_payload(
        self,
        recipe: dict[str, Any] | None = None,
        items: dict[str, Any] | None = None,
    ) -> None:
        if recipe is not None:
            self.recipe_data = json.dumps(recipe, ensure_ascii=False, sort_keys=True)
        if items is not None:
            self.items_data = json.dumps(items, ensure_ascii=False, sort_keys=True)

    def add_user_fields(self, fields: list[str] | set[str]) -> None:
        current = set(self.user_field_list())
        current.update(str(field) for field in fields if field)
        self.user_fields = json.dumps(sorted(current), ensure_ascii=False)

    def add_edited_item_keys(self, keys: list[str] | set[str]) -> None:
        current = set(self.edited_item_key_list())
        current.update(str(key) for key in keys if key)
        self.edited_item_keys = json.dumps(sorted(current), ensure_ascii=False)

    def scrape_payload(self) -> dict[str, Any]:
        return {
            "recipe": self.recipe_payload(),
            "items": self.items_payload(),
        }

    def obj_to_draft_dict(self) -> dict[str, Any]:
        result = self.obj_to_dict()
        result["recipe"] = self.recipe_payload()
        result["items"] = self.items_payload()
        result["edited_fields"] = self.user_field_list()
        result["edited_item_keys"] = self.edited_item_key_list()
        result["scrape_requests"] = [request.obj_to_dict() for request in self.requests]
        # Remove raw JSON text columns; the parsed payloads above are the API
        # representation used by clients.
        for column_name in (
            "recipe_data",
            "items_data",
            "user_fields",
            "edited_item_keys",
        ):
            result.pop(column_name, None)
        return result

    @classmethod
    def find_by_fingerprint(
        cls, household_id: int, url_fingerprint: str
    ) -> RecipeScrapeDraft | None:
        return cls.query.filter(
            cls.household_id == household_id,
            cls.url_fingerprint == url_fingerprint,
        ).first()


class RecipeScrapeRequest(Model):
    """One HTTP scrape attempt linked to its original scrape draft."""

    __tablename__ = "recipe_scrape_request"

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)
    draft_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("recipe_scrape_draft.id"), nullable=True, index=True
    )
    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=False, index=True
    )
    request_id: Mapped[str] = db.Column(db.String(64), nullable=False, unique=True)
    parent_request_id: Mapped[str | None] = db.Column(db.String(64), index=True)
    attempt_number: Mapped[int] = db.Column(
        db.Integer, nullable=False, default=1, server_default="1"
    )
    url: Mapped[str] = db.Column(db.String(2048), nullable=False)
    status: Mapped[str] = db.Column(db.String(32), nullable=False, default="started")
    error: Mapped[str | None] = db.Column(db.Text)

    draft: Mapped[RecipeScrapeDraft | None] = cast(
        Mapped["RecipeScrapeDraft | None"],
        db.relationship("RecipeScrapeDraft", back_populates="requests"),
    )

    @classmethod
    def find_by_request_id(cls, request_id: str) -> RecipeScrapeRequest | None:
        return cls.query.filter(cls.request_id == request_id).first()

    def mark_succeeded(self) -> None:
        self.status = "succeeded"
        self.error = None
        db.session.add(self)

    def mark_failed(self, error: str | Exception | None) -> None:
        self.status = "failed"
        self.error = str(error or "Scrape failed")[:2000]
        db.session.add(self)
