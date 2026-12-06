from __future__ import annotations
from typing import Self, TYPE_CHECKING, cast

from flask_jwt_extended import current_user
from app import db
from app.config import UPLOAD_FOLDER
from app.errors import ForbiddenRequest, UnauthorizedRequest
from app.helpers import DbModelAuthorizeMixin
from app.models.user import User
import os
from sqlalchemy.orm import Mapped

from app.models.household import HouseholdMember
from app.service.file_access_adjudicator import (
    FileReference,
    FileReferenceKind,
    adjudicate_file_access,
)

Model = db.Model
if TYPE_CHECKING:
    from app.models import Household, Recipe, Expense
    from app.helpers.db_model_base import DbModelBase

    Model = DbModelBase


class File(Model, DbModelAuthorizeMixin):
    __tablename__ = "file"

    filename: Mapped[str] = db.Column(db.String(), primary_key=True)
    blur_hash: Mapped[str | None] = db.Column(db.String(length=40), nullable=True)
    created_by: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("user.id"), nullable=True
    )

    created_by_user: Mapped["User"] = cast(
        Mapped["User"],
        db.relationship(
            "User",
            foreign_keys=[created_by],
            uselist=False,
        ),
    )

    household: Mapped["Household"] = cast(
        Mapped["Household"],
        db.relationship(
            "Household",
            uselist=False,
        ),
    )
    recipe: Mapped["Recipe"] = cast(
        Mapped["Recipe"],
        db.relationship(
            "Recipe",
            uselist=False,
        ),
    )
    expense: Mapped["Expense"] = cast(
        Mapped["Expense"],
        db.relationship(
            "Expense",
            uselist=False,
        ),
    )
    profile_picture: Mapped["User"] = cast(
        Mapped["User"],
        db.relationship(
            "User",
            foreign_keys=[User.photo],
            uselist=False,
        ),
    )

    def delete(self):
        """
        Delete this instance of model from db
        """
        try:
            os.remove(os.path.join(UPLOAD_FOLDER, self.filename))
        except FileNotFoundError:
            pass
        db.session.delete(self)
        db.session.commit()

    def isUnused(self) -> bool:
        return (
            not self.household
            and not self.recipe
            and not self.expense
            and not self.profile_picture
        )

    def collect_references(self) -> list[FileReference]:
        """Collect every current row referencing this filename.

        The legacy one-to-one ORM relationships cannot represent a filename
        reused by several recipes or other entry types.  Query the foreign keys
        directly so a multi-reference attachment is adjudicated as a whole.
        """
        from app.models import Expense, Household, Recipe, User

        references: list[FileReference] = []

        for household in Household.query.filter(Household.photo == self.filename).all():
            references.append(
                FileReference(
                    kind=FileReferenceKind.HOUSEHOLD,
                    household_id=household.id,
                    entry_id=household.id,
                )
            )

        for recipe in Recipe.query.filter(Recipe.photo == self.filename).all():
            references.append(
                FileReference(
                    kind=FileReferenceKind.RECIPE,
                    household_id=recipe.household_id,
                    entry_id=recipe.id,
                    visibility=recipe.visibility,
                )
            )

        for expense in Expense.query.filter(Expense.photo == self.filename).all():
            references.append(
                FileReference(
                    kind=FileReferenceKind.EXPENSE,
                    household_id=expense.household_id,
                    entry_id=expense.id,
                )
            )

        for user in User.query.filter(User.photo == self.filename).all():
            references.append(
                FileReference(
                    kind=FileReferenceKind.PROFILE,
                    entry_id=user.id,
                )
            )

        return references

    def checkAuthorized(
        self, requires_admin: bool = False, household_id: int | None = None
    ):
        references = self.collect_references()
        member_household_ids: set[int] = set()
        admin_household_ids: set[int] = set()

        if current_user:
            memberships = HouseholdMember.find_by_user(current_user.id)
            member_household_ids = {
                membership.household_id for membership in memberships
            }
            admin_household_ids = {
                membership.household_id
                for membership in memberships
                if membership.admin or membership.owner
            }

        verdict = adjudicate_file_access(
            authenticated=bool(current_user),
            is_server_admin=bool(current_user and current_user.admin),
            is_creator=bool(current_user and self.created_by == current_user.id),
            references=references,
            member_household_ids=member_household_ids,
            member_admin_household_ids=admin_household_ids,
            explicit_household_id=household_id,
            requires_admin=requires_admin,
        )

        if verdict.allowed:
            return

        if not current_user:
            raise UnauthorizedRequest()
        raise ForbiddenRequest(verdict.reason or "Request forbidden")

    @classmethod
    def find(cls, filename: str) -> Self | None:
        """
        Find the row with specified id
        """
        return cls.query.filter(cls.filename == filename).first()
