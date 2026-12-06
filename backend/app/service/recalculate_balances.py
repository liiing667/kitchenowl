from sqlalchemy import func

from app import db
from app.models import Expense, ExpensePaidFor, Household, HouseholdMember, LedgerAudit


def _calculated_balance(household_id: int, member: HouseholdMember) -> float:
    """Calculate one membership's balance from canonical expense rows."""
    balance = float(
        Expense.query.with_entities(func.sum(Expense.amount).label("balance"))
        .filter(
            Expense.paid_by_id == member.user_id,
            Expense.household_id == household_id,
        )
        .first()
        .balance
        or 0
    )

    paid_for_rows = ExpensePaidFor.query.filter(
        ExpensePaidFor.user_id == member.user_id,
        ExpensePaidFor.expense_id.in_(
            db.session.query(Expense.id)
            .filter(Expense.household_id == household_id)
            .scalar_subquery()
        ),
    ).all()
    for paid_for in paid_for_rows:
        factor_sum = (
            Expense.query.with_entities(
                func.sum(ExpensePaidFor.factor).label("factor_sum")
            )
            .filter(ExpensePaidFor.expense_id == paid_for.expense_id)
            .first()
            .factor_sum
        )
        if factor_sum:
            balance -= (paid_for.factor / factor_sum) * paid_for.expense.amount
    return round(balance, 2)


def recalculateBalances(
    household_id: int,
    *,
    actor_user_id: int | None = None,
    reason: str = "balance_recalculated",
    create_audit: bool = True,
) -> dict:
    """Recompute stored member balances and retain an audit record.

    Soft-removed memberships are included in the recomputation as historical
    ledger participants, but authorization and active member pages continue
    to exclude them.  The audit payload keeps before/after balances so a later
    correction can be traced without rewriting expense history.
    """
    household = Household.find_by_id(household_id)
    ledger_version = household.ledger_version if household else 1
    members = HouseholdMember.find_by_household(household_id, include_removed=True)
    changes: list[dict] = []

    for member in members:
        before = round(float(member.expense_balance or 0), 2)
        after = _calculated_balance(household_id, member)
        member.expense_balance = after
        member.save()
        change = {
            "user_id": member.user_id,
            "member_version": member.member_version,
            "active": member.removed_at is None,
            "removed_at": member.removed_at.isoformat() if member.removed_at else None,
            "before_balance": before,
            "after_balance": after,
            "changed": before != after,
        }
        changes.append(change)

    audit = None
    if create_audit:
        changed_members = [change for change in changes if change["changed"]]
        removed_participants = [change for change in changes if not change["active"]]
        audit = LedgerAudit.record(
            household_id=household_id,
            audit_type="balance_recalculated",
            summary=f"Recalculated balances ({reason})",
            actor_user_id=actor_user_id,
            ledger_version_from=ledger_version,
            ledger_version_to=ledger_version,
            payload={
                "reason": reason,
                "changes": changes,
                "changed_member_count": len(changed_members),
                "removed_participants": removed_participants,
            },
        )

    return {
        "audit_id": audit.id if audit else None,
        "ledger_version": ledger_version,
        "changes": changes,
    }
