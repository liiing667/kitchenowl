"""Domain tests for unified family timezone, ledger version, and membership
attribution.

These tests exercise the framework-independent ledger rules directly.  They
cover the exact cross-month scenario from the workflow:

* one UTC instant is December in ``Asia/Shanghai`` but November in
  ``America/Los_Angeles``;
* a legacy report/detail bundle migrates to one canonical family month and
  reconciles totals with detail allocations;
* a removed member remains in historical attribution/audit data but is not an
  active balance-page member and cannot access the household;
* recalculated balances use the app's paid-minus-shared convention.
"""

from datetime import datetime, timezone

import pytest

from app.util.family_expense_ledger import (
    build_monthly_ledger_report,
    calculate_member_balances,
    can_access_household_member,
    family_month_bounds,
    family_month_key,
    migrate_report_bundle,
    normalize_timezone,
    split_by_factors,
    summarize_overview_entries,
)


CROSS_MONTH_INSTANT = "2026-11-30T16:30:00+00:00"
SHANGHAI = "Asia/Shanghai"
LOS_ANGELES = "America/Los_Angeles"


def test_cross_month_instant_has_different_device_months_but_one_family_month():
    assert family_month_key(CROSS_MONTH_INSTANT, SHANGHAI) == "2026-12"
    assert family_month_key(CROSS_MONTH_INSTANT, LOS_ANGELES) == "2026-11"
    assert family_month_key(CROSS_MONTH_INSTANT, SHANGHAI) == "2026-12"

    december_start, december_end = family_month_bounds("2026-12", SHANGHAI)
    assert december_start == datetime(2026, 11, 30, 16, tzinfo=timezone.utc)
    assert december_end == datetime(2026, 12, 31, 16, tzinfo=timezone.utc)

    november_start, november_end = family_month_bounds("2026-11", SHANGHAI)
    assert november_end == datetime(2026, 11, 30, 16, tzinfo=timezone.utc)
    assert (
        datetime.fromisoformat(CROSS_MONTH_INSTANT).astimezone(timezone.utc)
        >= november_end
    )
    assert (
        december_start
        <= datetime.fromisoformat(CROSS_MONTH_INSTANT).astimezone(timezone.utc)
        < december_end
    )


def test_timezone_validation_defaults_to_utc():
    assert normalize_timezone(None) == "UTC"
    assert normalize_timezone("") == "UTC"
    assert normalize_timezone(" Asia/Shanghai ") == SHANGHAI
    with pytest.raises(ValueError):
        normalize_timezone("Not/A/Timezone")


def test_equal_split_uses_integer_cents_and_always_sums():
    assert split_by_factors(36000, [1, 1, 1]) == [12000, 12000, 12000]
    shares = split_by_factors(100, [1, 1, 1])
    assert sum(shares) == 100
    # The one-cent remainder goes to the first participant on an exact tie.
    assert shares == [34, 33, 33]
    with pytest.raises(ValueError):
        split_by_factors(100, [0, 0])


def _legacy_bundle():
    return {
        "report_id": "legacy-monthly-report-2026-11",
        "household_id": 69101,
        "timezone": "UTC",
        "reported_total": 360.0,
        "rows": [
            {
                "source_report_id": "legacy-row-1",
                "client_bill_id": "cross-month-supermarket-360",
                "name": "跨月超市采购",
                "amount": 360.0,
                "date_ms": int(
                    datetime.fromisoformat(CROSS_MONTH_INSTANT).timestamp() * 1000
                ),
                "paid_by_id": 1,
                "paid_for": [
                    {"user_id": 1, "factor": 1, "member_version": 1},
                    {"user_id": 2, "factor": 1, "member_version": 1},
                    {"user_id": 3, "factor": 1, "member_version": 1},
                ],
                "device_views": [
                    {"device": "phone-alice", "timezone": SHANGHAI},
                    {"device": "phone-bob", "timezone": LOS_ANGELES},
                ],
            }
        ],
    }


def test_migrate_report_bundle_canonicalizes_month_and_reconciles():
    result = migrate_report_bundle(
        _legacy_bundle(),
        timezone_name=SHANGHAI,
        target_ledger_version=2,
        batch_id="flow-batch-69101",
    )

    assert result.batch_id == "flow-batch-69101"
    assert result.timezone == SHANGHAI
    assert result.ledger_version == 2
    assert result.canonical_total_minor == 36000
    assert result.reconciled is True
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["family_month"] == "2026-12"
    assert entry["migration_batch_id"] == "flow-batch-69101"
    assert [item["share_minor"] for item in entry["paid_for"]] == [
        12000,
        12000,
        12000,
    ]
    # Both device labels are retained as diagnostics; the conflicting LA month
    # must not become the canonical family month.
    manifest = result.manifest[0]
    assert manifest["device_months"]["phone-alice"] == "2026-12"
    assert manifest["device_months"]["phone-bob"] == "2026-11"
    assert any("phone-bob displays 2026-11" in warning for warning in result.warnings)


def test_report_and_balance_page_separate_active_members_from_removed_history():
    migration = migrate_report_bundle(
        _legacy_bundle(),
        timezone_name=SHANGHAI,
        target_ledger_version=2,
        batch_id="flow-batch-69101",
    )
    entries = migration.entries
    memberships = [
        {
            "user_id": 1,
            "member_version": 1,
            "admin": True,
            "owner": True,
            "removed_at": None,
        },
        {
            "user_id": 2,
            "member_version": 1,
            "admin": True,
            "owner": False,
            "removed_at": None,
        },
        {
            "user_id": 3,
            "member_version": 1,
            "admin": True,
            "owner": False,
            "removed_at": "2026-12-07T00:10:00+00:00",
        },
    ]

    december = build_monthly_ledger_report(
        household_id=69101,
        timezone_name=SHANGHAI,
        ledger_version=2,
        month="2026-12",
        entries=entries,
        memberships=memberships,
    )
    november = build_monthly_ledger_report(
        household_id=69101,
        timezone_name=SHANGHAI,
        ledger_version=2,
        month="2026-11",
        entries=entries,
        memberships=memberships,
    )

    assert december["reconciled"] is True
    assert december["total_amount"] == 360.0
    assert november["total_amount"] == 0.0

    active_ids = {member["user_id"] for member in december["active_members"]}
    former_ids = {member["user_id"] for member in december["former_members"]}
    assert active_ids == {1, 2}
    assert former_ids == {3}

    balances = calculate_member_balances(entries, memberships)
    assert balances[1]["balance"] == pytest.approx(240.0)
    assert balances[2]["balance"] == pytest.approx(-120.0)
    assert balances[3]["balance"] == pytest.approx(-120.0)
    assert balances[3]["active"] is False

    # Historical attribution is preserved in the monthly report detail.
    carol_allocation = december["entries"][0]["allocations"][2]
    assert carol_allocation["user_id"] == 3
    assert carol_allocation["share_amount"] == 120.0
    assert december["member_balances"][3]["removed_at"] is not None

    # Removal revokes future API/access decisions but does not erase history.
    carol_membership = memberships[2]
    allowed, reason = can_access_household_member(carol_membership, 3)
    assert allowed is False
    assert reason == "membership_removed"
    assert can_access_household_member(memberships[0], 1)[0] is True
    assert (
        can_access_household_member(carol_membership, 3, server_admin=True)[0] is True
    )


def test_report_detects_report_total_mismatch_without_losing_details():
    bundle = _legacy_bundle()
    bundle["reported_total"] = 300.0
    result = migrate_report_bundle(
        bundle, timezone_name=SHANGHAI, target_ledger_version=2
    )
    assert result.canonical_total_minor == 36000
    assert result.reported_total_minor == 30000
    assert result.reconciled is False
    assert any("Report total" in warning for warning in result.warnings)


def test_overview_aggregates_cross_month_bill_in_family_timezone_day_bucket():
    entries = [
        {
            "id": 9101,
            "amount": 360.0,
            "date": CROSS_MONTH_INSTANT,
            "category_id": None,
            "exclude_from_statistics": False,
            "paid_for": [
                {"user_id": 1, "factor": 1},
                {"user_id": 2, "factor": 1},
                {"user_id": 3, "factor": 1},
            ],
        }
    ]
    now = "2026-12-07T00:43:00+08:00"
    december = summarize_overview_entries(
        entries,
        timezone_name=SHANGHAI,
        frame=2,
        step_ago=0,
        now=now,
    )
    november = summarize_overview_entries(
        entries,
        timezone_name=SHANGHAI,
        frame=2,
        step_ago=1,
        now=now,
    )

    assert december["by_category"] == {-1: 360.0}
    assert december["by_subframe"] == {"2026-12-01": 360.0}
    assert december["month_key"] == "2026-12"
    assert november["by_category"] == {}
    assert november["by_subframe"] == {}
    assert november["month_key"] == "2026-11"

    personal = summarize_overview_entries(
        entries,
        timezone_name=SHANGHAI,
        frame=2,
        step_ago=0,
        now=now,
        personal_user_id=3,
    )
    assert personal["by_category"] == {-1: 120.0}
    assert personal["by_subframe"] == {"2026-12-01": 120.0}
