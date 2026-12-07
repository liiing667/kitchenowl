from typing import Any, Self, TYPE_CHECKING, cast

from app import db
from app.service.suggestion_scope import (
    STATUS_ACTIVE,
    STATUS_DIAGNOSTIC,
    STATUS_STALE,
    build_scope,
)
from sqlalchemy.orm import Mapped

Model = db.Model
if TYPE_CHECKING:
    from app.helpers.db_model_base import DbModelBase

    Model = DbModelBase


class SuggestionRun(Model):
    """One scoped execution of the purchase-history suggestion job.

    A run is bound to a household, shopping list, category (``0`` for the
    household-wide run) and a catalog version.  Only ``active`` runs of the
    currently requested scope may feed user-visible suggestions; ``stale`` and
    ``diagnostic`` rows are retained purely for troubleshooting.
    """

    __tablename__ = "suggestion_run"

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)

    household_id: Mapped[int] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=False, index=True
    )
    shoppinglist_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("shoppinglist.id"), nullable=True, index=True
    )
    category_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("category.id"), nullable=True, index=True
    )

    suggestion_scope_epoch: Mapped[str] = db.Column(
        db.String(128), nullable=False, index=True
    )
    catalog_version: Mapped[str] = db.Column(db.String(64), nullable=False)

    #: active, stale or diagnostic (see app.service.suggestion_scope)
    status: Mapped[str] = db.Column(
        db.String(16), nullable=False, default=STATUS_ACTIVE, index=True
    )

    instance_count: Mapped[int] = db.Column(db.Integer, default=0)
    rule_count: Mapped[int] = db.Column(db.Integer, default=0)
    diagnostics: Mapped[str | None] = db.Column(db.Text, nullable=True)

    @classmethod
    def create_run(
        cls,
        household_id: int,
        shoppinglist_id: int | None,
        category_id: int | None,
        version: str,
        instance_count: int = 0,
        rule_count: int = 0,
        diagnostics: dict[str, Any] | None = None,
        status: str = STATUS_ACTIVE,
    ) -> Self:
        import json

        return cls(
            household_id=household_id,
            shoppinglist_id=shoppinglist_id,
            category_id=category_id,
            catalog_version=version,
            suggestion_scope_epoch=build_scope(
                household_id, category_id, shoppinglist_id, version
            ),
            status=status,
            instance_count=instance_count,
            rule_count=rule_count,
            diagnostics=json.dumps(diagnostics or {}, sort_keys=True),
        ).save()

    @classmethod
    def mark_scope_diagnostic(cls, household_id: int) -> int:
        """Demote all previous runs of a household to diagnostic cache."""
        updated = (
            cls.query.filter(cls.household_id == household_id)
            .filter(cls.status == STATUS_ACTIVE)
            .update({cls.status: STATUS_DIAGNOSTIC}, synchronize_session=False)
        )
        db.session.commit()
        return cast(int, updated)

    @classmethod
    def mark_stale(cls, run_id: int) -> None:
        run = cls.find_by_id(run_id)
        if run:
            run.status = STATUS_STALE
            run.save()

    @classmethod
    def get_active(cls, epoch: str) -> Self | None:
        return cls.query.filter(
            cls.suggestion_scope_epoch == epoch,
            cls.status == STATUS_ACTIVE,
        ).first()

    @classmethod
    def latest_for_household(cls, household_id: int) -> Self | None:
        return (
            cls.query.filter(cls.household_id == household_id)
            .order_by(cls.id.desc())
            .first()
        )
