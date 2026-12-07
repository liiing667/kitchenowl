from typing import Self, TYPE_CHECKING, cast
from app import db
from app.service.suggestion_scope import STATUS_ACTIVE, STATUS_DIAGNOSTIC
from sqlalchemy.orm import Mapped

Model = db.Model
if TYPE_CHECKING:
    from app.models import Item
    from app.helpers.db_model_base import DbModelBase

    Model = DbModelBase


class Association(Model):
    __tablename__ = "association"

    id: Mapped[int] = db.Column(db.Integer, primary_key=True)

    antecedent_id: Mapped[int] = db.Column(db.Integer, db.ForeignKey("item.id"))
    consequent_id: Mapped[int] = db.Column(db.Integer, db.ForeignKey("item.id"))
    support: Mapped[float] = db.Column(db.Float)
    confidence: Mapped[float] = db.Column(db.Float)
    lift: Mapped[float] = db.Column(db.Float)

    # Scope of the suggestion run that produced this rule.  Rules are only
    # ever served as active suggestions within their own household/scope;
    # rules of older catalog versions are retained as diagnostic cache.
    household_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("household.id"), nullable=True, index=True
    )
    shoppinglist_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("shoppinglist.id"), nullable=True, index=True
    )
    category_id: Mapped[int | None] = db.Column(
        db.Integer, db.ForeignKey("category.id"), nullable=True, index=True
    )
    suggestion_scope_epoch: Mapped[str | None] = db.Column(
        db.String(128), nullable=True, index=True
    )
    catalog_version: Mapped[str | None] = db.Column(db.String(64), nullable=True)
    status: Mapped[str] = db.Column(
        db.String(16), nullable=False, server_default=STATUS_ACTIVE
    )

    antecedent: Mapped["Item"] = cast(
        Mapped["Item"],
        db.relationship(
            "Item",
            uselist=False,
            foreign_keys=[antecedent_id],
            back_populates="antecedents",
        ),
    )
    consequent: Mapped["Item"] = cast(
        Mapped["Item"],
        db.relationship(
            "Item",
            uselist=False,
            foreign_keys=[consequent_id],
            back_populates="consequents",
        ),
    )

    @classmethod
    def create(
        cls,
        antecedent_id: int,
        consequent_id: int,
        support: float,
        confidence: float,
        lift: float,
        household_id: int | None = None,
        shoppinglist_id: int | None = None,
        category_id: int | None = None,
        suggestion_scope_epoch: str | None = None,
        catalog_version: str | None = None,
        status: str = STATUS_ACTIVE,
    ) -> Self:
        return cls(
            antecedent_id=antecedent_id,
            consequent_id=consequent_id,
            support=support,
            confidence=confidence,
            lift=lift,
            household_id=household_id,
            shoppinglist_id=shoppinglist_id,
            category_id=category_id,
            suggestion_scope_epoch=suggestion_scope_epoch,
            catalog_version=catalog_version,
            status=status,
        ).save()

    @classmethod
    def find_by_antecedent(
        cls,
        antecedent_id: int,
        household_id: int | None = None,
        epoch: str | None = None,
    ):
        query = cls.query.filter(cls.antecedent_id == antecedent_id)
        if household_id is not None:
            # Never leak another household's purchase history.
            query = query.filter(
                cls.household_id == household_id,
                cls.status == STATUS_ACTIVE,
            )
        if epoch is not None:
            query = query.filter(cls.suggestion_scope_epoch == epoch)
        return query.order_by(
            cls.lift.desc()
        )

    @classmethod
    def find_active_by_household(cls, household_id: int) -> list[Self]:
        return cls.query.filter(
            cls.household_id == household_id,
            cls.status == STATUS_ACTIVE,
        ).all()

    @classmethod
    def mark_household_diagnostic(
        cls, household_id: int, commit: bool = True
    ) -> int:
        """Demote the household's active rules to diagnostic cache."""
        updated = (
            cls.query.filter(
                cls.household_id == household_id,
                cls.status == STATUS_ACTIVE,
            )
            .update({cls.status: STATUS_DIAGNOSTIC}, synchronize_session=False)
        )
        if commit:
            db.session.commit()
        return cast(int, updated)

    @classmethod
    def mark_scope_stale(cls, epoch: str) -> int:
        updated = (
            cls.query.filter(
                cls.suggestion_scope_epoch == epoch,
                cls.status == STATUS_ACTIVE,
            )
            .update({cls.status: STATUS_DIAGNOSTIC}, synchronize_session=False)
        )
        db.session.commit()
        return cast(int, updated)

    @classmethod
    def find_all(cls) -> list[Self]:
        return cls.query.all()

    @classmethod
    def delete_all(cls):
        cls.query.delete()
        db.session.commit()
