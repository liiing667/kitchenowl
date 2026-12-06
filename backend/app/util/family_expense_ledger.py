"""Framework-independent rules for the family expense timezone/ledger flow.

KitchenOwl stores expense instants as UTC.  The month shown on a phone must
never be derived from that phone's device timezone: a cross-month purchase can
be on December 1 in one family member's timezone and November 30 in another.
The household owns the reporting timezone and a monotonic ledger version.

This module intentionally uses only the Python standard library so the same
rules can be unit-tested and executed by the end-to-end workflow script even
when the full Flask dependency set is not installed locally.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from re import fullmatch
from typing import Any, Mapping, Sequence
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_FAMILY_TIMEZONE = "UTC"
MONTH_KEY_RE = r"^(\d{4})-(0[1-9]|1[0-2])$"


class FamilyLedgerError(ValueError):
    """Base class for invalid family ledger input."""


class LedgerMigrationError(FamilyLedgerError):
    """A legacy report cannot be safely migrated into the canonical ledger."""


def normalize_timezone(timezone_name: str | None) -> str:
    """Return a validated IANA timezone name, defaulting to UTC."""
    if timezone_name is None or str(timezone_name).strip() == "":
        return DEFAULT_FAMILY_TIMEZONE
    name = str(timezone_name).strip()
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:  # pragma: no cover - defensive
        raise FamilyLedgerError(f"Unknown family timezone: {name}") from exc
    return name


def _zone(timezone_name: str | None) -> ZoneInfo:
    return ZoneInfo(normalize_timezone(timezone_name))


def as_utc(value: datetime | date | int | float | None) -> datetime:
    """Normalize datetimes, dates, and epoch milliseconds/seconds to UTC."""
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)):
        # API timestamps are milliseconds; accept seconds as a convenience.
        seconds = (
            float(value) / 1000.0
            if abs(float(value)) > 10_000_000_000
            else float(value)
        )
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (
            parsed.astimezone(timezone.utc)
            if parsed.tzinfo
            else parsed.replace(tzinfo=timezone.utc)
        )
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc)
            if value.tzinfo
            else value.replace(tzinfo=timezone.utc)
        )
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    raise FamilyLedgerError(f"Unsupported date value: {value!r}")


def iso_utc(value: datetime | date | int | float | None) -> str:
    return as_utc(value).isoformat().replace("+00:00", "Z")


def family_month_key(
    occurred_at: datetime | date | int | float | None,
    timezone_name: str | None,
) -> str:
    """Return the canonical ``YYYY-MM`` family month for an instant."""
    return as_utc(occurred_at).astimezone(_zone(timezone_name)).strftime("%Y-%m")


def device_month_key(
    occurred_at: datetime | date | int | float | None,
    device_timezone: str | None,
) -> str:
    """Return the month a phone using ``device_timezone`` would display."""
    return family_month_key(occurred_at, device_timezone)


def family_month_bounds(
    month_key: str, timezone_name: str | None
) -> tuple[datetime, datetime]:
    """Return ``[start_utc, end_utc)`` for a canonical family month."""
    match = fullmatch(MONTH_KEY_RE, month_key or "")
    if not match:
        raise FamilyLedgerError(f"Invalid family month key: {month_key!r}")
    year, month = int(match.group(1)), int(match.group(2))
    tz = _zone(timezone_name)
    start_local = datetime(year, month, 1, 0, 0, 0, tzinfo=tz)
    if month == 12:
        end_local = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz)
    else:
        end_local = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def shift_month(month_start: datetime, months: int) -> datetime:
    """Shift a timezone-aware first-of-month datetime by whole months."""
    total = month_start.month - 1 + months
    year = month_start.year + total // 12
    month = total % 12 + 1
    return month_start.replace(year=year, month=month, day=1)


def family_period_bounds(
    frame: int,
    step_ago: int,
    *,
    now: datetime | date | int | float | None = None,
    timezone_name: str | None = None,
) -> tuple[datetime, datetime, str]:
    """Return UTC half-open bounds and a stable local period key.

    Frame values match the API enum: 0=daily, 1=weekly, 2=monthly, 3=yearly.
    ``step_ago=0`` is the current family-timezone period.
    """
    tz_name = normalize_timezone(timezone_name)
    current_local = as_utc(now).astimezone(_zone(tz_name))
    frame = int(frame)
    step_ago = max(0, int(step_ago))

    if frame == 3:
        start_local = datetime(current_local.year, 1, 1, tzinfo=_zone(tz_name))
        start_local = start_local.replace(year=current_local.year - step_ago)
        end_local = start_local.replace(year=start_local.year + 1)
        period_key = start_local.strftime("%Y")
    elif frame == 2:
        current_month_start = current_local.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        start_local = shift_month(current_month_start, -step_ago)
        end_local = shift_month(start_local, 1)
        period_key = start_local.strftime("%Y-%m")
    elif frame == 1:
        monday = current_local - timedelta(days=current_local.weekday())
        start_local = (monday - timedelta(weeks=step_ago)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end_local = start_local + timedelta(days=7)
        period_key = start_local.strftime("%Y-%m-%d")
    elif frame == 0:
        start_local = (current_local - timedelta(days=step_ago)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end_local = start_local + timedelta(days=1)
        period_key = start_local.strftime("%Y-%m-%d")
    else:
        raise FamilyLedgerError(f"Unsupported overview frame: {frame}")

    return (
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
        period_key,
    )


def to_minor(amount: Any) -> int:
    """Convert a major-unit decimal/float/string to integer cents."""
    if isinstance(amount, bool):
        raise FamilyLedgerError("Boolean is not a monetary amount")
    if isinstance(amount, int):
        return amount * 100
    if amount is None:
        return 0
    decimal_amount = Decimal(str(amount)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return int(decimal_amount * 100)


def to_major(amount_minor: int) -> float:
    return round(int(amount_minor) / 100, 2)


def split_by_factors(total_minor: int, factors: Sequence[int]) -> list[int]:
    """Split integer cents proportionally using largest-remainder allocation."""
    weights = [max(0, int(factor or 0)) for factor in factors]
    factor_sum = sum(weights)
    if factor_sum <= 0:
        raise FamilyLedgerError("Expense split factors must have a positive sum")

    total = int(total_minor)
    exact = [
        Decimal(total) * Decimal(weight) / Decimal(factor_sum) for weight in weights
    ]
    shares = [int(item.to_integral_value(rounding=ROUND_FLOOR)) for item in exact]
    remainder = total - sum(shares)
    # Largest fractional parts first; ties keep the original participant order.
    remainders = [item - Decimal(floor) for item, floor in zip(exact, shares)]
    # Tie-break by original participant order so allocation is deterministic.
    order = sorted(range(len(weights)), key=lambda i: (-remainders[i], i))
    for index in order[:remainder]:
        shares[index] += 1
    return shares


def _entry_amount_minor(entry: Mapping[str, Any]) -> int:
    if "amount_minor" in entry and entry["amount_minor"] is not None:
        return int(entry["amount_minor"])
    return to_minor(entry.get("amount", 0))


def _participants(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    participants = entry.get("paid_for") or entry.get("participants") or []
    return [p for p in participants if p is not None]


def allocate_entry(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return canonical per-participant shares for one expense."""
    participants = _participants(entry)
    if not participants:
        return []
    total_minor = _entry_amount_minor(entry)
    factors = [p.get("factor", 1) for p in participants]
    shares = split_by_factors(total_minor, factors)
    result: list[dict[str, Any]] = []
    for participant, share_minor in zip(participants, shares):
        user_id = participant.get("user_id") or participant.get("id")
        if user_id is None:
            raise FamilyLedgerError("Expense participant is missing user_id")
        result.append(
            {
                "user_id": int(user_id),
                "factor": int(participant.get("factor", 1) or 1),
                "share_minor": share_minor,
                "share_amount": to_major(share_minor),
                "member_version": participant.get("member_version"),
            }
        )
    return result


def calculate_member_balances(
    entries: Sequence[Mapping[str, Any]],
    memberships: Sequence[Mapping[str, Any]]
    | Mapping[int, Mapping[str, Any]]
    | None = None,
) -> dict[int, dict[str, Any]]:
    """Calculate ``paid - allocated`` balances in integer cents.

    Removed memberships are still returned for historical audit, but callers
    must not present them as current access-holding members.
    """
    membership_by_user: dict[int, Mapping[str, Any]] = {}
    if isinstance(memberships, Mapping):
        membership_by_user = {int(k): v for k, v in memberships.items()}
    elif memberships:
        for membership in memberships:
            membership_by_user[int(membership["user_id"])] = membership

    balances: dict[int, dict[str, Any]] = {}

    def bucket(user_id: int) -> dict[str, Any]:
        if user_id not in balances:
            membership = membership_by_user.get(user_id, {})
            balances[user_id] = {
                "user_id": user_id,
                "paid_minor": 0,
                "allocated_minor": 0,
                "balance_minor": 0,
                "balance": 0.0,
                "active": bool(
                    membership.get("removed_at") is None
                    and membership.get("active", True)
                ),
                "member_version": membership.get("member_version", 1),
                "removed_at": membership.get("removed_at"),
            }
        return balances[user_id]

    for entry in entries:
        amount_minor = _entry_amount_minor(entry)
        payer_id = entry.get("paid_by_id") or entry.get("paid_by_user_id")
        if payer_id is not None:
            payer = bucket(int(payer_id))
            payer["paid_minor"] += amount_minor
        for allocation in allocate_entry(entry):
            participant = bucket(allocation["user_id"])
            participant["allocated_minor"] += allocation["share_minor"]

    for result in balances.values():
        result["balance_minor"] = result["paid_minor"] - result["allocated_minor"]
        result["balance"] = to_major(result["balance_minor"])
        result["paid_amount"] = to_major(result["paid_minor"])
        result["allocated_amount"] = to_major(result["allocated_minor"])
    return balances


def build_monthly_ledger_report(
    *,
    household_id: int,
    timezone_name: str | None,
    ledger_version: int,
    month: str,
    entries: Sequence[Mapping[str, Any]],
    memberships: Sequence[Mapping[str, Any]]
    | Mapping[int, Mapping[str, Any]]
    | None = None,
    include_excluded: bool = False,
    reported_total_minor: int | None = None,
) -> dict[str, Any]:
    """Build a reconciled canonical monthly report from ledger details."""
    tz_name = normalize_timezone(timezone_name)
    start_utc, end_utc = family_month_bounds(month, tz_name)
    selected: list[Mapping[str, Any]] = []
    for entry in entries:
        if not include_excluded and entry.get("exclude_from_statistics", False):
            continue
        occurred = as_utc(entry.get("date") or entry.get("occurred_at"))
        if (
            start_utc <= occurred < end_utc
            and family_month_key(occurred, tz_name) == month
        ):
            selected.append(entry)

    report_entries: list[dict[str, Any]] = []
    allocation_total = 0
    detail_total = 0
    for entry in selected:
        amount_minor = _entry_amount_minor(entry)
        detail_total += amount_minor
        allocations = allocate_entry(entry)
        allocation_total += sum(item["share_minor"] for item in allocations)
        occurred = as_utc(entry.get("date") or entry.get("occurred_at"))
        report_entries.append(
            {
                "expense_id": entry.get("id") or entry.get("expense_id"),
                "source_ref": entry.get("source_ref") or entry.get("source_report_id"),
                "name": entry.get("name", ""),
                "amount_minor": amount_minor,
                "amount": to_major(amount_minor),
                "occurred_at_utc": iso_utc(occurred),
                "family_month": month,
                "ledger_version": entry.get("ledger_version", ledger_version),
                "migration_batch_id": entry.get("migration_batch_id"),
                "paid_by_id": entry.get("paid_by_id") or entry.get("paid_by_user_id"),
                "category_id": entry.get("category_id"),
                "exclude_from_statistics": bool(
                    entry.get("exclude_from_statistics", False)
                ),
                "allocations": allocations,
            }
        )

    balances = calculate_member_balances(selected, memberships)
    active_members = [balance for balance in balances.values() if balance["active"]]
    former_members = [balance for balance in balances.values() if not balance["active"]]
    active_members.sort(key=lambda item: item["user_id"])
    former_members.sort(key=lambda item: item["user_id"])

    reported_minor = None if reported_total_minor is None else int(reported_total_minor)
    reconciled = allocation_total == detail_total
    if reported_minor is not None:
        reconciled = reconciled and reported_minor == detail_total

    return {
        "household_id": int(household_id),
        "timezone": tz_name,
        "ledger_version": int(ledger_version),
        "period": {
            "month": month,
            "start_utc": iso_utc(start_utc),
            "end_utc": iso_utc(end_utc),
        },
        "total_minor": detail_total,
        "total_amount": to_major(detail_total),
        "detail_total_minor": detail_total,
        "allocation_total_minor": allocation_total,
        "reported_total_minor": reported_minor,
        "reconciled": bool(reconciled),
        "entries": report_entries,
        "member_balances": balances,
        "active_members": active_members,
        "former_members": former_members,
    }


def summarize_overview_entries(
    entries: Sequence[Mapping[str, Any]],
    *,
    timezone_name: str | None,
    frame: int,
    step_ago: int,
    now: datetime | date | int | float | None = None,
    personal_user_id: int | None = None,
) -> dict[str, Any]:
    """Aggregate one overview step using family timezone bucketing."""
    tz_name = normalize_timezone(timezone_name)
    start_utc, end_utc, period_key = family_period_bounds(
        frame, step_ago, now=now, timezone_name=tz_name
    )
    by_category: dict[int, float] = {}
    by_subframe: dict[str, float] = {}

    for entry in entries:
        if entry.get("exclude_from_statistics", False):
            continue
        occurred = as_utc(entry.get("date") or entry.get("occurred_at"))
        if not (start_utc <= occurred < end_utc):
            continue

        amount = float(entry.get("amount") or 0)
        factor = 1.0
        if personal_user_id is not None:
            participants = _participants(entry)
            own = next(
                (
                    p
                    for p in participants
                    if int(p.get("user_id") or p.get("id")) == int(personal_user_id)
                ),
                None,
            )
            if own is None:
                continue
            factor_sum = sum(int(p.get("factor", 1) or 1) for p in participants)
            if factor_sum <= 0:
                continue
            factor = int(own.get("factor", 1) or 1) / factor_sum

        effective_amount = round(amount * factor, 2)
        category_key = int(entry.get("category_id") or -1)
        by_category[category_key] = round(
            by_category.get(category_key, 0.0) + effective_amount, 2
        )

        local_dt = occurred.astimezone(_zone(tz_name))
        if frame == 3:
            bucket_key = local_dt.strftime("%Y-%m")
        elif frame == 0:
            bucket_key = local_dt.strftime("%Y-%m-%d %H")
        else:
            bucket_key = local_dt.strftime("%Y-%m-%d")
        by_subframe[bucket_key] = round(
            by_subframe.get(bucket_key, 0.0) + effective_amount, 2
        )

    return {
        "by_category": by_category,
        "by_subframe": by_subframe,
        "timezone": tz_name,
        "period_key": period_key,
        "month_key": period_key if int(frame) == 2 else None,
        "start_utc": iso_utc(start_utc),
        "end_utc": iso_utc(end_utc),
    }


@dataclass(frozen=True)
class MigrationResult:
    batch_id: str
    timezone: str
    ledger_version: int
    entries: list[dict[str, Any]]
    manifest: list[dict[str, Any]]
    warnings: list[str]
    canonical_total_minor: int
    reported_total_minor: int | None
    reconciled: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "timezone": self.timezone,
            "ledger_version": self.ledger_version,
            "entries": self.entries,
            "manifest": self.manifest,
            "warnings": self.warnings,
            "canonical_total_minor": self.canonical_total_minor,
            "reported_total_minor": self.reported_total_minor,
            "reconciled": self.reconciled,
        }


def migrate_report_bundle(
    bundle: Mapping[str, Any],
    *,
    timezone_name: str | None,
    target_ledger_version: int,
    batch_id: str | None = None,
) -> MigrationResult:
    """Migrate a legacy report/detail bundle into canonical ledger entries.

    The migration is idempotent within one bundle via ``client_bill_id`` /
    ``source_row_id``.  Device-local month labels are recorded as diagnostics
    but never used as the canonical family month.
    """
    tz_name = normalize_timezone(timezone_name or bundle.get("timezone"))
    batch = batch_id or f"ledger-migration-{uuid4().hex[:12]}"
    rows = bundle.get("rows") or bundle.get("details") or []
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise LedgerMigrationError("Report bundle must contain a rows/details list")

    reported_minor = bundle.get("reported_total_minor")
    if reported_minor is None and bundle.get("reported_total") is not None:
        reported_minor = to_minor(bundle["reported_total"])
    reported_minor = None if reported_minor is None else int(reported_minor)

    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    canonical_total = 0

    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise LedgerMigrationError(f"Report row {index} is not an object")
        source_key = str(
            row.get("client_bill_id")
            or row.get("source_report_id")
            or row.get("report_row_id")
            or f"row-{index}"
        )
        if source_key in seen:
            warnings.append(f"Duplicate report row ignored: {source_key}")
            continue
        seen.add(source_key)

        occurred = as_utc(
            row.get("date_ms") or row.get("date") or row.get("occurred_at")
        )
        family_month = family_month_key(occurred, tz_name)
        device_months = {}
        for view in row.get("device_views", []) or []:
            view_tz = view.get("timezone") or view.get("device_timezone")
            if view_tz:
                device_months[str(view.get("device") or view_tz)] = device_month_key(
                    occurred, view_tz
                )
        raw_device_month = row.get("device_month") or row.get("report_month")
        if raw_device_month and raw_device_month != family_month:
            warnings.append(
                f"{source_key}: device month {raw_device_month} != family month {family_month}"
            )
        for device, device_month in device_months.items():
            if device_month != family_month:
                warnings.append(
                    f"{source_key}: {device} displays {device_month}; canonical month is {family_month}"
                )

        amount_minor = _entry_amount_minor(row)
        allocations = allocate_entry(row) if _participants(row) else []
        canonical_entry = {
            "id": row.get("expense_id") or row.get("id"),
            "source_ref": source_key,
            "migration_batch_id": batch,
            "name": str(row.get("name", "Migrated expense")),
            "amount_minor": amount_minor,
            "amount": to_major(amount_minor),
            "date": iso_utc(occurred),
            "occurred_at_utc": iso_utc(occurred),
            "family_month": family_month,
            "ledger_version": int(target_ledger_version),
            "household_id": int(bundle.get("household_id", 0) or 0),
            "paid_by_id": int(row["paid_by_id"])
            if row.get("paid_by_id") is not None
            else (int(row["paid_by"]) if isinstance(row.get("paid_by"), int) else None),
            "category_id": row.get("category_id"),
            "exclude_from_statistics": bool(row.get("exclude_from_statistics", False)),
            "paid_for": allocations,
        }
        entries.append(canonical_entry)
        canonical_total += amount_minor
        manifest.append(
            {
                "source_key": source_key,
                "canonical_expense_id": canonical_entry["id"],
                "family_month": family_month,
                "device_months": device_months,
                "amount_minor": amount_minor,
                "allocation_total_minor": sum(
                    item["share_minor"] for item in allocations
                ),
                "status": "migrated",
            }
        )

    reconciled = all(
        item["allocation_total_minor"] == item["amount_minor"] for item in manifest
    ) and canonical_total == sum(item["amount_minor"] for item in manifest)
    if reported_minor is not None and reported_minor != canonical_total:
        reconciled = False
        warnings.append(
            f"Report total {to_major(reported_minor)} does not match migrated detail total "
            f"{to_major(canonical_total)}"
        )

    return MigrationResult(
        batch_id=batch,
        timezone=tz_name,
        ledger_version=int(target_ledger_version),
        entries=entries,
        manifest=manifest,
        warnings=warnings,
        canonical_total_minor=canonical_total,
        reported_total_minor=reported_minor,
        reconciled=reconciled,
    )


def can_access_household_member(
    membership: Mapping[str, Any] | None,
    user_id: int,
    *,
    server_admin: bool = False,
    requires_admin: bool = False,
) -> tuple[bool, str]:
    """Pure authorization rule used by API decorators and the flow check."""
    if server_admin:
        return True, "server_admin"
    if not membership:
        return False, "membership_not_found"
    if int(membership.get("user_id", -1)) != int(user_id):
        return False, "membership_user_mismatch"
    if membership.get("removed_at") is not None or not membership.get("active", True):
        return False, "membership_removed"
    if requires_admin and not (membership.get("admin") or membership.get("owner")):
        return False, "admin_rights_required"
    return True, "active_member"
