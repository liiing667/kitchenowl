from datetime import datetime, timezone

from app.errors import NotFoundRequest
from app.models import HouseholdMember, LedgerAudit


def _transfer_ownership(member: HouseholdMember) -> None:
    if not member.owner:
        return
    active_members = HouseholdMember.find_by_household(member.household_id)
    new_owner = next(
        (
            candidate
            for candidate in active_members
            if candidate != member and (candidate.admin or candidate.owner)
        ),
        next((candidate for candidate in active_members if candidate != member), None),
    )
    if new_owner is not None and new_owner != member:
        new_owner.admin = True
        new_owner.owner = True
        new_owner.save()


def remove_household_member(
    household_id: int,
    user_id: int,
    *,
    actor_user_id: int | None = None,
) -> tuple[HouseholdMember, LedgerAudit | None]:
    """Soft-remove a member while preserving ledger rows and audit history."""
    member = HouseholdMember.find_by_ids(household_id, user_id, include_removed=True)
    if member is None:
        raise NotFoundRequest()
    if member.removed_at is not None:
        return member, None

    before = member.obj_to_user_dict()
    _transfer_ownership(member)
    member.removed_at = datetime.now(timezone.utc)
    # Access checks use the removed_at marker; clearing privilege flags also
    # prevents stale admin/owner state from being reused on a later re-invite.
    member.admin = False
    member.owner = False
    member.save()

    audit = LedgerAudit.record(
        household_id=household_id,
        audit_type="member_removed",
        summary=f"Member {user_id} removed from household {household_id}",
        actor_user_id=actor_user_id,
        member_user_id=user_id,
        payload={
            "before": before,
            "member_version": member.member_version,
            "removed_at": member.removed_at.isoformat(),
            "ledger_history_preserved": True,
        },
    )
    return member, audit


def upsert_household_member(
    household_id: int,
    user_id: int,
    *,
    admin: bool | None = None,
    actor_user_id: int | None = None,
) -> HouseholdMember:
    """Create, update, or re-invite a household membership.

    Re-inviting a previously removed user creates a new membership version while
    retaining the same user id and all historical expense participation.
    """
    member = HouseholdMember.find_by_ids(household_id, user_id, include_removed=True)
    if member is None:
        member = HouseholdMember()
        member.household_id = household_id
        member.user_id = user_id
        member.owner = False
        member.admin = True

    rejoined = member.removed_at is not None
    previous_version = member.member_version or 1
    if rejoined:
        member.removed_at = None
        member.member_version = previous_version + 1

    if admin is not None:
        member.admin = admin

    member.save()
    if rejoined:
        LedgerAudit.record(
            household_id=household_id,
            audit_type="member_rejoined",
            summary=f"Member {user_id} re-joined household {household_id}",
            actor_user_id=actor_user_id,
            member_user_id=user_id,
            ledger_version_from=previous_version,
            ledger_version_to=member.member_version,
            payload={
                "previous_member_version": previous_version,
                "current_member_version": member.member_version,
                "historical_expense_attribution_preserved": True,
            },
        )
    return member
