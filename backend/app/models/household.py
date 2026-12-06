from datetime import datetime
from typing import TYPE_CHECKING, Any, List, Self, cast

from sqlalchemy.orm import Mapped

from app import db
from app.helpers.db_list_type import DbListType

Model = db.Model
if TYPE_CHECKING:
    from app.models import (
        Item,
        Shoppinglist,
        Category,
        Recipe,
        Tag,
        Expense,
        ExpenseCategory,
        User,
        File,
    )
    from app.helpers.db_model_base import DbModelBase

    Model = DbModelBase


class Household(Model):
    __tablename__ = "household"

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)
    name: Mapped[str] = db.Column(db.String(128), nullable=False)
    photo: Mapped[str | None] = db.Column(db.String(), db.ForeignKey("file.filename"))
    language: Mapped[str] = db.Column(db.String())
    currency: Mapped[str] = db.Column(db.String(), nullable=True)
    # IANA timezone used for family monthly reporting and ledger buckets.
    # Existing households default to UTC to preserve the historical behavior.
    timezone: Mapped[str] = db.Column(
        db.String(64), nullable=False, default="UTC", server_default="UTC"
    )
    # Monotonic version of the canonical report/ledger settings and migrations.
    ledger_version: Mapped[int] = db.Column(
        db.Integer, nullable=False, default=1, server_default="1"
    )
    planner_feature: Mapped[bool] = db.Column(
        db.Boolean(), nullable=False, default=True
    )
    expenses_feature: Mapped[bool] = db.Column(
        db.Boolean(), nullable=False, default=True
    )
    description: Mapped[str | None] = db.Column(db.String())
    link: Mapped[str | None] = db.Column(db.String(255))
    # For households that have verified their authenticity
    verified: Mapped[bool | None] = db.Column(db.Boolean, default=False)

    view_ordering: Mapped[List[str]] = db.Column(DbListType(), default=list())

    items: Mapped[List["Item"]] = cast(
        Mapped[List["Item"]],
        db.relationship(
            "Item",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    shoppinglists: Mapped[List["Shoppinglist"]] = cast(
        Mapped[List["Shoppinglist"]],
        db.relationship(
            "Shoppinglist",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    categories: Mapped[List["Category"]] = cast(
        Mapped[List["Category"]],
        db.relationship(
            "Category",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    recipes: Mapped[List["Recipe"]] = cast(
        Mapped[List["Recipe"]],
        db.relationship(
            "Recipe",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    tags: Mapped[List["Tag"]] = cast(
        Mapped[List["Tag"]],
        db.relationship(
            "Tag",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    expenses: Mapped[List["Expense"]] = cast(
        Mapped[List["Expense"]],
        db.relationship(
            "Expense",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    expenseCategories: Mapped[List["ExpenseCategory"]] = cast(
        Mapped[List["ExpenseCategory"]],
        db.relationship(
            "ExpenseCategory",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    member: Mapped[List["HouseholdMember"]] = cast(
        Mapped[List["HouseholdMember"]],
        db.relationship(
            "HouseholdMember",
            back_populates="household",
            cascade="all, delete-orphan",
        ),
    )
    active_members: Mapped[List["HouseholdMember"]] = cast(
        Mapped[List["HouseholdMember"]],
        db.relationship(
            "HouseholdMember",
            primaryjoin=(
                "and_(Household.id == HouseholdMember.household_id, "
                "HouseholdMember.removed_at.is_(None))"
            ),
            viewonly=True,
            order_by="HouseholdMember.user_id",
        ),
    )
    photo_file: Mapped["File"] = cast(
        Mapped["File"],
        db.relationship(
            "File",
            back_populates="household",
            uselist=False,
        ),
    )

    def obj_to_dict(
        self,
        skip_columns: list[str] | None = None,
        include_columns: list[str] | None = None,
    ) -> dict[str, Any]:
        res = super().obj_to_dict(skip_columns, include_columns)
        res["member"] = [m.obj_to_user_dict() for m in self.active_members]
        res["former_member_count"] = sum(
            1 for member in self.member if member.removed_at is not None
        )
        res["default_shopping_list"] = self.shoppinglists[0].obj_to_dict()
        if self.photo_file:
            res["photo_hash"] = self.photo_file.blur_hash
        return res

    def obj_to_public_dict(self) -> dict[str, Any]:
        res = super().obj_to_dict(
            include_columns=[
                "id",
                "name",
                "photo",
                "language",
                "description",
                "link",
                "verified",
            ]
        )
        if self.photo_file:
            res["photo_hash"] = self.photo_file.blur_hash
        return res

    def obj_to_export_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "language": self.language,
            "currency": self.currency,
            "timezone": self.timezone,
            "ledger_version": self.ledger_version,
            "view_ordering": self.view_ordering,
            "planner_feature": self.planner_feature,
            "expenses_feature": self.expenses_feature,
            "member": [m.user.username for m in self.active_members],
            "former_members": [
                {
                    "username": m.user.username,
                    "member_version": m.member_version,
                    "removed_at": m.removed_at.isoformat() if m.removed_at else None,
                }
                for m in self.member
                if m.removed_at is not None
            ],
            "shoppinglists": [s.name for s in self.shoppinglists],
            "recipes": [s.obj_to_export_dict() for s in self.recipes],
            "items": [s.obj_to_export_dict() for s in self.items],
            "expenses": [s.obj_to_export_dict() for s in self.expenses],
        }


class HouseholdMember(Model):
    __tablename__ = "household_member"

    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), primary_key=True
    )
    user_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("user.id"), primary_key=True
    )

    owner: Mapped[bool] = db.Column(db.Boolean(), default=False, nullable=False)
    admin: Mapped[bool] = db.Column(db.Boolean(), default=True, nullable=False)

    expense_balance: Mapped[float] = db.Column(db.Float(), default=0, nullable=False)
    # Soft removal preserves expense participation and audit history while all
    # authorization and active-member queries exclude the row.
    removed_at: Mapped[datetime | None] = db.Column(db.DateTime, nullable=True)
    member_version: Mapped[int] = db.Column(
        db.Integer, nullable=False, default=1, server_default="1"
    )

    household: Mapped["Household"] = cast(
        Mapped["Household"],
        db.relationship(
            "Household",
            back_populates="member",
        ),
    )
    user: Mapped["User"] = cast(
        Mapped["User"],
        db.relationship(
            "User",
            back_populates="households",
        ),
    )

    def obj_to_user_dict(self) -> dict[str, Any]:
        res = self.user.obj_to_dict()
        res["owner"] = getattr(self, "owner")
        res["admin"] = getattr(self, "admin")
        res["expense_balance"] = getattr(self, "expense_balance")
        res["member_version"] = getattr(self, "member_version", 1)
        res["removed_at"] = (
            self.removed_at.isoformat() if self.removed_at is not None else None
        )
        return res

    def delete(self):
        if self.owner:
            newOwner = next(
                (m for m in self.household.member if m.admin and m != self),
                next((m for m in self.household.member if m != self), None),
            )
            if newOwner:
                newOwner.admin = True
                newOwner.owner = True
                newOwner.save()
            super().delete()
        else:
            super().delete()

    @classmethod
    def find_by_ids(
        cls,
        household_id: int,
        user_id: int,
        include_removed: bool = False,
    ) -> Self | None:
        return cls.query.filter(
            cls.household_id == household_id,
            cls.user_id == user_id,
            *([] if include_removed else [cls.removed_at.is_(None)]),
        ).first()

    @classmethod
    def find_by_household(
        cls, household_id: int, include_removed: bool = False
    ) -> list[Self]:
        return cls.query.filter(
            cls.household_id == household_id,
            *([] if include_removed else [cls.removed_at.is_(None)]),
        ).all()

    @classmethod
    def find_by_user(cls, user_id: int, include_removed: bool = False) -> list[Self]:
        return cls.query.filter(
            cls.user_id == user_id,
            *([] if include_removed else [cls.removed_at.is_(None)]),
        ).all()


class LedgerAudit(Model):
    """Immutable-ish audit trail for ledger corrections and membership changes."""

    __tablename__ = "ledger_audit"

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)
    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=False, index=True
    )
    audit_type: Mapped[str] = db.Column(db.String(64), nullable=False, index=True)
    actor_user_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("user.id"), nullable=True
    )
    member_user_id: Mapped[int | None] = db.Column(db.Integer, nullable=True, index=True)
    ledger_version_from: Mapped[int | None] = db.Column(db.Integer, nullable=True)
    ledger_version_to: Mapped[int | None] = db.Column(db.Integer, nullable=True)
    summary: Mapped[str] = db.Column(db.String(255), nullable=False, default="")
    payload: Mapped[dict[str, Any]] = db.Column(db.JSON, nullable=False, default=dict)

    def obj_to_dict(
        self,
        skip_columns: list[str] | None = None,
        include_columns: list[str] | None = None,
    ) -> dict[str, Any]:
        return super().obj_to_dict(skip_columns, include_columns)

    @classmethod
    def record(
        cls,
        *,
        household_id: int,
        audit_type: str,
        summary: str,
        actor_user_id: int | None = None,
        member_user_id: int | None = None,
        ledger_version_from: int | None = None,
        ledger_version_to: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> "LedgerAudit":
        audit = cls(
            household_id=household_id,
            audit_type=audit_type,
            actor_user_id=actor_user_id,
            member_user_id=member_user_id,
            ledger_version_from=ledger_version_from,
            ledger_version_to=ledger_version_to,
            summary=summary[:255],
            payload=payload or {},
        )
        return audit.save()
