#!/usr/bin/env python3
"""Run the family expense timezone and ledger permission acceptance flow."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "artifacts" / "family-expense-timezone-ledger"
DB_PATH = OUTPUT_DIR / "family_expense_ledger_flow.sqlite3"

HOUSEHOLD_ID = 69101
ALICE_ID, BOB_ID, CAROL_ID, EXPENSE_ID = 1, 2, 3, 9101
BATCH_ID = "flow-69101-timezone-ledger-v2"
FAMILY_TZ = "Asia/Shanghai"
SH_TZ = "Asia/Shanghai"
LA_TZ = "America/Los_Angeles"
CROSS_AT = "2026-11-30T16:30:00+00:00"


def load_ledger():
    path = ROOT / "backend/app/util/family_expense_ledger.py"
    spec = importlib.util.spec_from_file_location("family_expense_ledger_flow", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fel = load_ledger()


class FlowError(RuntimeError):
    pass


def write_json(name: str, data: Any) -> Path:
    path = OUTPUT_DIR / name
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def cst_now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def connect_db() -> sqlite3.Connection:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE user (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL);
        CREATE TABLE household (id INTEGER PRIMARY KEY, name TEXT NOT NULL, timezone TEXT NOT NULL, ledger_version INTEGER NOT NULL);
        CREATE TABLE household_member (
          household_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
          owner INTEGER NOT NULL DEFAULT 0, admin INTEGER NOT NULL DEFAULT 1,
          expense_balance REAL NOT NULL DEFAULT 0, removed_at TEXT, member_version INTEGER NOT NULL DEFAULT 1,
          PRIMARY KEY(household_id, user_id));
        CREATE TABLE expense (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, amount REAL NOT NULL, date TEXT NOT NULL,
          household_id INTEGER NOT NULL, paid_by_id INTEGER NOT NULL,
          exclude_from_statistics INTEGER NOT NULL DEFAULT 0, family_month TEXT,
          ledger_version INTEGER, migration_batch_id TEXT);
        CREATE TABLE expense_paid_for (
          expense_id INTEGER NOT NULL, user_id INTEGER NOT NULL, factor INTEGER NOT NULL,
          member_version INTEGER, PRIMARY KEY(expense_id, user_id));
        CREATE TABLE ledger_audit (
          id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL, audit_type TEXT NOT NULL,
          actor_user_id INTEGER, member_user_id INTEGER, ledger_version_from INTEGER,
          ledger_version_to INTEGER, summary TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
        """
    )
    return conn


def seed(conn):
    conn.executemany(
        "INSERT INTO user VALUES (?,?,?)",
        [
            (ALICE_ID, "alice", "Alice · 上海手机"),
            (BOB_ID, "bob", "Bob · 洛杉矶手机"),
            (CAROL_ID, "carol", "Carol · 旧权限成员"),
        ],
    )
    conn.execute(
        "INSERT INTO household VALUES (?,?,?,?)",
        (HOUSEHOLD_ID, "暖居家庭", FAMILY_TZ, 1),
    )
    conn.executemany(
        "INSERT INTO household_member (household_id,user_id,owner,admin,expense_balance) VALUES (?,?,?,?,?)",
        [
            (HOUSEHOLD_ID, ALICE_ID, 1, 1, 0.0),
            (HOUSEHOLD_ID, BOB_ID, 0, 1, 0.0),
            (HOUSEHOLD_ID, CAROL_ID, 0, 1, 0.0),
        ],
    )
    conn.commit()


def bundle():
    event = datetime.fromisoformat(CROSS_AT)
    sh_month = fel.device_month_key(CROSS_AT, SH_TZ)
    la_month = fel.device_month_key(CROSS_AT, LA_TZ)
    utc_month = fel.device_month_key(CROSS_AT, "UTC")
    start, end = fel.family_month_bounds("2026-12", "UTC")
    in_utc_dec = start <= event < end
    return {
        "report_id": "legacy-device-report-bundle-69101",
        "household_id": HOUSEHOLD_ID,
        "timezone": "UTC",
        "reported_total": 360.0,
        "created_at": cst_now(),
        "pre_fix_device_projection": {
            "instant_utc": CROSS_AT,
            "phone_alice_shanghai": {
                "timezone": SH_TZ,
                "local_time": event.astimezone(ZoneInfo(SH_TZ)).isoformat(
                    timespec="minutes"
                ),
                "report_month": sh_month,
            },
            "phone_bob_los_angeles": {
                "timezone": LA_TZ,
                "local_time": event.astimezone(ZoneInfo(LA_TZ)).isoformat(
                    timespec="minutes"
                ),
                "report_month": la_month,
            },
            "legacy_server_utc": {
                "timezone": "UTC",
                "bucket_month": utc_month,
                "december_window_contains_bill": in_utc_dec,
                "december_detail_total_before_fix": 0.0 if not in_utc_dec else 360.0,
            },
            "conflict": "Shanghai sees 2026-12; Los Angeles and legacy UTC bucketing see 2026-11.",
        },
        "rows": [
            {
                "source_report_id": "legacy-report-row-cross-month",
                "client_bill_id": "cross-month-supermarket-360",
                "name": "跨月超市采购（米面油）",
                "amount": 360.0,
                "date_ms": int(event.timestamp() * 1000),
                "paid_by_id": ALICE_ID,
                "paid_for": [
                    {"user_id": u, "factor": 1, "member_version": 1}
                    for u in (ALICE_ID, BOB_ID, CAROL_ID)
                ],
                "device_views": [
                    {"device": "phone-alice", "timezone": SH_TZ},
                    {"device": "phone-bob", "timezone": LA_TZ},
                ],
            }
        ],
    }


def audit(
    conn,
    *,
    kind,
    summary,
    actor=None,
    member=None,
    v_from=None,
    v_to=None,
    payload,
    created_at=None,
):
    cur = conn.execute(
        "INSERT INTO ledger_audit (household_id,audit_type,actor_user_id,member_user_id,ledger_version_from,ledger_version_to,summary,payload,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            HOUSEHOLD_ID,
            kind,
            actor,
            member,
            v_from,
            v_to,
            summary,
            json.dumps(payload, ensure_ascii=False),
            created_at or cst_now(),
        ),
    )
    return cur.lastrowid


def insert_migration(conn, migration):
    entry = migration.entries[0]
    entry["id"] = EXPENSE_ID
    conn.execute(
        "INSERT INTO expense (id,name,amount,date,household_id,paid_by_id,exclude_from_statistics,family_month,ledger_version,migration_batch_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            EXPENSE_ID,
            entry["name"],
            entry["amount"],
            entry["date"],
            HOUSEHOLD_ID,
            entry["paid_by_id"],
            0,
            entry["family_month"],
            entry["ledger_version"],
            entry["migration_batch_id"],
        ),
    )
    for share in entry["paid_for"]:
        conn.execute(
            "INSERT INTO expense_paid_for VALUES (?,?,?,?)",
            (
                EXPENSE_ID,
                share["user_id"],
                share["factor"],
                share.get("member_version"),
            ),
        )
    conn.execute(
        "UPDATE household SET ledger_version=? WHERE id=?",
        (migration.ledger_version, HOUSEHOLD_ID),
    )
    audit(
        conn,
        kind="report_migration",
        summary=f"Migrated {migration.batch_id}",
        actor=ALICE_ID,
        v_from=1,
        v_to=migration.ledger_version,
        payload=migration.to_dict(),
    )
    conn.commit()


def entries(conn):
    result = []
    for e in conn.execute(
        "SELECT * FROM expense WHERE household_id=? ORDER BY id", (HOUSEHOLD_ID,)
    ):
        item = dict(e)
        item["exclude_from_statistics"] = bool(e["exclude_from_statistics"])
        item["paid_for"] = [
            dict(p)
            for p in conn.execute(
                "SELECT user_id,factor,member_version FROM expense_paid_for WHERE expense_id=? ORDER BY user_id",
                (e["id"],),
            )
        ]
        result.append(item)
    return result


def memberships(conn):
    return [
        dict(m)
        for m in conn.execute(
            "SELECT * FROM household_member WHERE household_id=? ORDER BY user_id",
            (HOUSEHOLD_ID,),
        )
    ]


def recalc(conn, reason, actor):
    ms = memberships(conn)
    balances = fel.calculate_member_balances(entries(conn), ms)
    changes = []
    for m in ms:
        uid = m["user_id"]
        before = round(float(m["expense_balance"] or 0), 2)
        after = balances[uid]["balance"]
        conn.execute(
            "UPDATE household_member SET expense_balance=? WHERE household_id=? AND user_id=?",
            (after, HOUSEHOLD_ID, uid),
        )
        changes.append(
            {
                "user_id": uid,
                "member_version": m["member_version"],
                "active": m["removed_at"] is None,
                "removed_at": m["removed_at"],
                "before_balance": before,
                "after_balance": after,
                "changed": before != after,
            }
        )
    aid = audit(
        conn,
        kind="balance_recalculated",
        summary=f"Recalculated after {reason}",
        actor=actor,
        v_from=2,
        v_to=2,
        payload={"reason": reason, "changes": changes},
    )
    conn.commit()
    return {"audit_id": aid, "changes": changes, "balances": balances}


def remove_carol(conn):
    removed = cst_now()
    before = dict(
        conn.execute(
            "SELECT * FROM household_member WHERE household_id=? AND user_id=?",
            (HOUSEHOLD_ID, CAROL_ID),
        ).fetchone()
    )
    conn.execute(
        "UPDATE household_member SET removed_at=?, admin=0, owner=0 WHERE household_id=? AND user_id=?",
        (removed, HOUSEHOLD_ID, CAROL_ID),
    )
    aid = audit(
        conn,
        kind="member_removed",
        summary=f"Removed member {CAROL_ID}",
        actor=ALICE_ID,
        member=CAROL_ID,
        v_from=2,
        v_to=2,
        created_at=removed,
        payload={
            "before": before,
            "removed_at": removed,
            "future_access_revoked": True,
            "historical_ledger_preserved": True,
        },
    )
    conn.commit()
    return {"audit_id": aid, "removed_at": removed}


def audit_trail(conn):
    out = []
    for a in conn.execute("SELECT * FROM ledger_audit ORDER BY id"):
        item = dict(a)
        item["payload"] = json.loads(item["payload"])
        out.append(item)
    return out


def member_page(conn, report, access):
    users = {u["id"]: dict(u) for u in conn.execute("SELECT * FROM user")}
    h = conn.execute("SELECT * FROM household WHERE id=?", (HOUSEHOLD_ID,)).fetchone()
    all_m = memberships(conn)

    def view(b, active):
        u = users[b["user_id"]]
        m = next(x for x in all_m if x["user_id"] == b["user_id"])
        return {
            "id": u["id"],
            "username": u["username"],
            "name": u["name"],
            "owner": bool(m["owner"]),
            "admin": bool(m["admin"]),
            "expense_balance": b["balance"],
            "member_version": b.get("member_version", 1),
            "active": active,
            "removed_at": b.get("removed_at"),
            "paid_amount": b["paid_amount"],
            "allocated_amount": b["allocated_amount"],
        }

    active_members = [view(x, True) for x in report["active_members"]]
    former = [view(x, False) for x in report["former_members"]]
    return {
        "page": f"/household/{HOUSEHOLD_ID}/balances",
        "household": {
            "id": h["id"],
            "name": h["name"],
            "currency": "CNY",
            "timezone": h["timezone"],
            "ledger_version": h["ledger_version"],
        },
        "members": active_members,
        "chart_member_distribution": [
            {"user_id": m["id"], "name": m["name"], "balance": m["expense_balance"]}
            for m in active_members
        ],
        "former_member_history": former,
        "access_checks": access,
        "note": "Balance page renders active members; removed member history remains in report/detail/audit.",
    }


def summary_md(result, dec, nov, page):
    checks = "\n".join(
        f"- {'✅' if c['passed'] else '❌'} {c['name']}: {c['detail']}"
        for c in result["checks"]
    )
    active = "\n".join(
        f"  - {m['name']}（id={m['id']}）余额 {m['expense_balance']:+.2f} CNY"
        for m in page["members"]
    )
    former = "\n".join(
        f"  - {m['name']}（id={m['id']}，v{m['member_version']}）历史余额 {m['expense_balance']:+.2f} CNY，removed_at={m['removed_at']}"
        for m in page["former_member_history"]
    )
    access = "\n".join(
        f"  - user_id={a['user_id']}: allowed={a['allowed']} ({a['reason']})"
        for a in page["access_checks"]
    )
    warnings = (
        "\n".join(f"  - {w}" for w in result["migration"]["warnings"]) or "  - 无"
    )
    return f"""# 家庭支出报表时区与账本权限流程结果

- 运行时间：{result["run_at"]}
- 家庭：{page["household"]["name"]}（id={HOUSEHOLD_ID}）
- 统一时区：`{page["household"]["timezone"]}`；账本版本：`{page["household"]["ledger_version"]}`
- 跨月时刻：`{CROSS_AT}`；上海手机=2026-12，洛杉矶手机=2026-11，家庭 canonical=2026-12
- 迁移批次：`{BATCH_ID}`

## 断言

{checks}

## 月报核对

- 2026-12 总额：{dec["total_amount"]:.2f} CNY；明细 {dec["detail_total_minor"] / 100:.2f}；分摊 {dec["allocation_total_minor"] / 100:.2f}；reconciled={dec["reconciled"]}
- 2026-11 总额：{nov["total_amount"]:.2f} CNY
- 账单：{dec["entries"][0]["name"]} id={EXPENSE_ID}，family_month=`{dec["entries"][0]["family_month"]}`
- Carol 历史份额：{dec["entries"][0]["allocations"][2]["share_amount"]:.2f} CNY

迁移诊断：
{warnings}

## 成员余额页

当前成员：
{active}

历史成员：
{former}

访问裁决：
{access}

## 审计

`ledger_audit.json` 与 SQLite `ledger_audit` 表保留 report_migration / member_removed /
balance_recalculated 及 before/after；移除成员未删除 expense_paid_for 历史分摊。
"""


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    run_at = cst_now()
    conn = connect_db()
    checks = []

    def check(name, ok, detail):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})
        if not ok:
            raise FlowError(f"{name}: {detail}")

    try:
        seed(conn)
        b = bundle()
        write_json("legacy_report_bundle.json", b)
        p = b["pre_fix_device_projection"]
        check(
            "两台手机月份分歧",
            p["phone_alice_shanghai"]["report_month"] == "2026-12"
            and p["phone_bob_los_angeles"]["report_month"] == "2026-11",
            "Shanghai=2026-12, LA=2026-11",
        )

        migration = fel.migrate_report_bundle(
            b, timezone_name=FAMILY_TZ, target_ledger_version=2, batch_id=BATCH_ID
        )
        check(
            "迁移平衡",
            migration.reconciled and migration.canonical_total_minor == 36000,
            f"total={migration.canonical_total_minor} minor",
        )
        insert_migration(conn, migration)

        removal = remove_carol(conn)
        rec = recalc(conn, "member_removed_and_ledger_v2", ALICE_ID)
        es, ms = entries(conn), memberships(conn)
        dec = fel.build_monthly_ledger_report(
            household_id=HOUSEHOLD_ID,
            timezone_name=FAMILY_TZ,
            ledger_version=2,
            month="2026-12",
            entries=es,
            memberships=ms,
        )
        nov = fel.build_monthly_ledger_report(
            household_id=HOUSEHOLD_ID,
            timezone_name=FAMILY_TZ,
            ledger_version=2,
            month="2026-11",
            entries=es,
            memberships=ms,
        )
        write_json("monthly_report_2026-12.json", dec)
        write_json("monthly_report_2026-11.json", nov)

        check(
            "12月月报=明细",
            dec["total_minor"] == 36000 and dec["reconciled"],
            "360.00 CNY",
        )
        check("11月 canonical 无账单", nov["total_minor"] == 0, "0.00 CNY")
        e0 = dec["entries"][0]
        check(
            "canonical 月份与批次",
            e0["family_month"] == "2026-12" and e0["migration_batch_id"] == BATCH_ID,
            "expense 9101",
        )
        carol_share = e0["allocations"][2]
        check(
            "Carol 历史份额",
            carol_share["user_id"] == CAROL_ID and carol_share["share_minor"] == 12000,
            "120.00 CNY",
        )
        active_ids = {x["user_id"] for x in dec["active_members"]}
        former_ids = {x["user_id"] for x in dec["former_members"]}
        check(
            "余额页当前成员", active_ids == {ALICE_ID, BOB_ID}, str(sorted(active_ids))
        )
        check("Carol 历史成员", former_ids == {CAROL_ID}, str(sorted(former_ids)))

        decisions = [
            (CAROL_ID, next(m for m in ms if m["user_id"] == CAROL_ID), False),
            (ALICE_ID, next(m for m in ms if m["user_id"] == ALICE_ID), True),
            (BOB_ID, next(m for m in ms if m["user_id"] == BOB_ID), False),
        ]
        access = []
        for uid, m, admin_required in decisions:
            allowed, reason = fel.can_access_household_member(
                m, uid, requires_admin=admin_required
            )
            access.append({"user_id": uid, "allowed": allowed, "reason": reason})
        check(
            "Carol 访问撤销",
            access[0]["allowed"] is False
            and access[0]["reason"] == "membership_removed",
            access[0]["reason"],
        )
        check("Alice/Bob 可访问", all(a["allowed"] for a in access[1:]), "active")

        bal = rec["balances"]
        check(
            "余额归属",
            bal[ALICE_ID]["balance"] == 240.0
            and bal[BOB_ID]["balance"] == -120.0
            and bal[CAROL_ID]["balance"] == -120.0
            and bal[CAROL_ID]["active"] is False,
            "Alice +240; Bob -120; Carol historical -120",
        )

        page = member_page(conn, dec, access)
        write_json("member_balance_page.json", page)
        audits = audit_trail(conn)
        write_json("ledger_audit.json", audits)
        kinds = {a["audit_type"] for a in audits}
        check(
            "审计事件完整",
            {"report_migration", "member_removed", "balance_recalculated"} <= kinds,
            ", ".join(sorted(kinds)),
        )
        ra = next(a for a in audits if a["audit_type"] == "member_removed")
        check(
            "移除审计保留历史",
            ra["payload"]["historical_ledger_preserved"] is True
            and ra["payload"]["before"]["user_id"] == CAROL_ID,
            f"audit {ra['id']}",
        )

        result = {
            "flow": "家庭支出报表时区与账本权限",
            "run_at": run_at,
            "status": "passed",
            "household_id": HOUSEHOLD_ID,
            "timezone": FAMILY_TZ,
            "ledger_version": 2,
            "batch_id": BATCH_ID,
            "cross_month_instant_utc": CROSS_AT,
            "device_months": {
                "phone_alice_shanghai": "2026-12",
                "phone_bob_los_angeles": "2026-11",
                "family_canonical": "2026-12",
            },
            "migration": migration.to_dict(),
            "removal": removal,
            "recalculation": {"audit_id": rec["audit_id"], "changes": rec["changes"]},
            "access_checks": access,
            "monthly_totals": {
                "2026-12": dec["total_amount"],
                "2026-11": nov["total_amount"],
            },
            "member_balances": {
                str(k): {"balance": v["balance"], "active": v["active"]}
                for k, v in bal.items()
            },
            "audit_count": len(audits),
            "checks": checks,
            "evidence_dir": str(OUTPUT_DIR.relative_to(ROOT)),
        }
        write_json("flow_result.json", result)
        (OUTPUT_DIR / "flow_summary.md").write_text(
            summary_md(result, dec, nov, page), encoding="utf-8"
        )
        print(f"FLOW_OK: {len(checks)} checks passed")
        print(f"Evidence: {OUTPUT_DIR}")
        for c in checks:
            print(f"  [PASS] {c['name']}: {c['detail']}")
        return 0
    except Exception as exc:
        failure = {
            "flow": "家庭支出报表时区与账本权限",
            "run_at": run_at,
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "checks": checks,
            "evidence_dir": str(OUTPUT_DIR.relative_to(ROOT)),
        }
        write_json("flow_result.json", failure)
        print(f"FLOW_FAILED: {failure['error']}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
