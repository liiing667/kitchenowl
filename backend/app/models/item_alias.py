from typing import Any, TYPE_CHECKING, cast

from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from app import db
from app.helpers import DbModelAuthorizeMixin

Model = db.Model
if TYPE_CHECKING:
    from app.models import Household
    from app.helpers.db_model_base import DbModelBase

    Model = DbModelBase


class ItemAlias(Model, DbModelAuthorizeMixin):
    """Traceable directed alias created when one item identity is merged.

    The source item is normally removed from the active catalog after its
    history and relations have been moved.  The integer source id and the
    exact original spelling are retained here so old receipts, trends and
    automatic classification can still resolve the retired identity.
    """

    __tablename__ = "item_alias"
    __table_args__ = (
        UniqueConstraint(
            "household_id",
            "source_item_id",
            "target_item_id",
            name="uq_item_alias_household_source_target",
        ),
    )

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)
    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=False, index=True
    )
    target_item_id: Mapped[int] = db.Column(db.Integer, nullable=False, index=True)
    source_item_id: Mapped[int] = db.Column(db.Integer, nullable=False, index=True)
    source_name: Mapped[str] = db.Column(db.String(128), nullable=False)
    target_name: Mapped[str] = db.Column(db.String(128), nullable=False)
    normalized_source_name: Mapped[str] = db.Column(
        db.String(128), nullable=False, index=True
    )
    merge_batch_id: Mapped[str | None] = db.Column(db.String(128), index=True)
    reason: Mapped[str] = db.Column(
        db.String(64), nullable=False, server_default="manual_merge"
    )

    household: Mapped["Household"] = cast(
        Mapped["Household"],
        db.relationship("Household", uselist=False),
    )

    def obj_to_dict(
        self,
        skip_columns: list[str] | None = None,
        include_columns: list[str] | None = None,
    ) -> dict[str, Any]:
        result = super().obj_to_dict(skip_columns, include_columns)
        # Keep the API stable and make datetime values explicitly serializable
        # even when this model is used outside Flask's JSON provider.
        for timestamp_column in ("created_at", "updated_at"):
            value = result.get(timestamp_column)
            if hasattr(value, "isoformat"):
                result[timestamp_column] = value.isoformat()
        return result

    @classmethod
    def all_from_household(cls, household_id: int) -> list["ItemAlias"]:
        return (
            cls.query.filter(cls.household_id == household_id)
            .order_by(cls.id.asc())
            .all()
        )

    @classmethod
    def edges_for_household(cls, household_id: int) -> list[tuple[int, int]]:
        return [
            (alias.source_item_id, alias.target_item_id)
            for alias in cls.all_from_household(household_id)
        ]
