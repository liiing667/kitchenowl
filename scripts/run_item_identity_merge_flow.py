#!/usr/bin/env python3
"""Run the end-to-end "item identity merge and historical aliases" flow.

The witness uses the production stdlib identity rules from
``backend/app/service/item_identity.py`` and a SQLite ledger with the same
tables/columns used by the KitchenOwl item, history, association, expense and
alias models.  It intentionally exercises the complete scenario offline:

1. create two whitespace-only item spellings plus untouched items;
2. merge the spaced variant into the canonical item;
3. move history/association rules and write a traceable alias;
4. recompute purchase and expense trends and classify receipts;
5. attempt the reverse merge and verify that the cycle is rejected;
6. write JSON/Markdown/SQLite evidence under artifacts/.

The script has no third-party dependencies and can be run with the system
Python even when the full Flask backend environment is not installed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CORE_MODULE_PATH = ROOT / "backend" / "app" / "service" / "item_identity.py"
DEFAULT_OUTPUT_DIR = ROOT / "artifacts" / "item-identity-history-aliases"

HOUSEHOLD_ID = 69083
BATCH_ID = "flow-69083-item-identity-aliases"
CANONICAL_ITEM_ID = 6908301
SPACED_SOURCE_ID = 6908302
BREAD_ITEM_ID = 6908303
EGG_ITEM_ID = 6908304
DAIRY_CATEGORY_ID = 6908320
BAKERY_CATEGORY_ID = 6908321
SHOPPING_LIST_ID = 6908310


def load_identity_core() -> Any:
    spec = importlib.util.spec_from_file_location(
        "kitchenowl_item_identity_core", CORE_MODULE_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load identity core from {CORE_MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def now_local_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def create_database(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            path.unlink()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    conn.executescript(
        """
        CREATE TABLE household (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            timezone TEXT NOT NULL
        );

        CREATE TABLE category (
            id INTEGER PRIMARY KEY,
            household_id INTEGER NOT NULL,
            name TEXT NOT NULL
        );

        CREATE TABLE shoppinglist (
            id INTEGER PRIMARY KEY,
            household_id INTEGER NOT NULL,
            name TEXT NOT NULL
        );

        CREATE TABLE item (
            id INTEGER PRIMARY KEY,
            household_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            category_id INTEGER,
            support REAL NOT NULL DEFAULT 0,
            ordering INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE history (
            id INTEGER PRIMARY KEY,
            shoppinglist_id INTEGER NOT NULL,
            item_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE association (
            id INTEGER PRIMARY KEY,
            antecedent_id INTEGER NOT NULL,
            consequent_id INTEGER NOT NULL,
            support REAL NOT NULL,
            confidence REAL NOT NULL,
            lift REAL NOT NULL
        );

        CREATE TABLE expense (
            id INTEGER PRIMARY KEY,
            household_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            amount REAL NOT NULL,
            date TEXT NOT NULL,
            category_name TEXT,
            exclude_from_statistics INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE item_alias (
            id INTEGER PRIMARY KEY,
            household_id INTEGER NOT NULL,
            target_item_id INTEGER,
            source_item_id INTEGER NOT NULL,
            source_name TEXT NOT NULL,
            target_name TEXT NOT NULL,
            normalized_source_name TEXT NOT NULL,
            merge_batch_id TEXT,
            reason TEXT NOT NULL DEFAULT 'manual_merge',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    conn.execute(
        "INSERT INTO household (id, name, timezone) VALUES (?, ?, ?)",
        (HOUSEHOLD_ID, "暖厨家庭", "Asia/Shanghai"),
    )
    conn.executemany(
        "INSERT INTO category (id, household_id, name) VALUES (?, ?, ?)",
        [
            (DAIRY_CATEGORY_ID, HOUSEHOLD_ID, "乳品"),
            (BAKERY_CATEGORY_ID, HOUSEHOLD_ID, "烘焙"),
        ],
    )
    conn.execute(
        "INSERT INTO shoppinglist (id, household_id, name) VALUES (?, ?, ?)",
        (SHOPPING_LIST_ID, HOUSEHOLD_ID, "Default"),
    )
    conn.executemany(
        """
        INSERT INTO item
            (id, household_id, name, category_id, support, ordering)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (CANONICAL_ITEM_ID, HOUSEHOLD_ID, "燕麦牛奶", DAIRY_CATEGORY_ID, 0.4, 2),
            (SPACED_SOURCE_ID, HOUSEHOLD_ID, "燕麦 牛奶", DAIRY_CATEGORY_ID, 0.3, 5),
            (BREAD_ITEM_ID, HOUSEHOLD_ID, "全麦面包", BAKERY_CATEGORY_ID, 0.2, 1),
            (EGG_ITEM_ID, HOUSEHOLD_ID, "鸡蛋", DAIRY_CATEGORY_ID, 0.1, 3),
        ],
    )

    history_rows = [
        (1, "2026-10-12T12:00:00+00:00", SPACED_SOURCE_ID, "2L", 12.8),
        (2, "2026-11-08T12:00:00+00:00", SPACED_SOURCE_ID, "1L", 15.0),
        (3, "2026-11-29T12:00:00+00:00", SPACED_SOURCE_ID, "1L", 14.5),
        (4, "2026-11-20T12:00:00+00:00", CANONICAL_ITEM_ID, "2L", 16.0),
        (5, "2026-12-01T12:00:00+00:00", CANONICAL_ITEM_ID, "1L", 13.9),
        (6, "2026-12-02T12:00:00+00:00", BREAD_ITEM_ID, "1个", 8.0),
    ]
    conn.executemany(
        """
        INSERT INTO history
            (id, shoppinglist_id, item_id, status, description, amount, created_at)
        VALUES (?, ?, ?, 'DROPPED', ?, ?, ?)
        """,
        [
            (
                row_id,
                SHOPPING_LIST_ID,
                item_id_for_history,
                description,
                amount,
                created_at,
            )
            for row_id, created_at, item_id_for_history, description, amount in history_rows
        ],
    )

    conn.executemany(
        """
        INSERT INTO association
            (id, antecedent_id, consequent_id, support, confidence, lift)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (1, SPACED_SOURCE_ID, BREAD_ITEM_ID, 0.25, 0.60, 1.80),
            (2, CANONICAL_ITEM_ID, EGG_ITEM_ID, 0.20, 0.55, 1.50),
        ],
    )
    conn.executemany(
        """
        INSERT INTO expense
            (id, household_id, name, amount, date, category_name,
             exclude_from_statistics)
        VALUES (?, ?, ?, ?, ?, ?, 0)
        """,
        [
            (
                9101,
                HOUSEHOLD_ID,
                "燕麦 牛奶",
                14.5,
                "2026-11-29T13:00:00+00:00",
                "乳品",
            ),
            (9102, HOUSEHOLD_ID, "燕麦牛奶", 13.9, "2026-12-01T13:00:00+00:00", "乳品"),
            (9103, HOUSEHOLD_ID, "全麦面包", 8.0, "2026-12-02T13:00:00+00:00", "烘焙"),
        ],
    )
    conn.commit()
    return conn


def settings_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT i.id, i.name, i.category_id AS category_id,
               c.name AS category_name, i.support, i.ordering
        FROM item i
        LEFT JOIN category c ON c.id = i.category_id
        WHERE i.household_id = ?
        ORDER BY i.id ASC
        """,
        (HOUSEHOLD_ID,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def export_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT i.name AS name, c.name AS category
        FROM item i
        LEFT JOIN category c ON c.id = i.category_id
        WHERE i.household_id = ?
        ORDER BY i.id ASC
        """,
        (HOUSEHOLD_ID,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def history_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT item_id, created_at, amount FROM history ORDER BY id ASC"
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def alias_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM item_alias ORDER BY id ASC").fetchall()
    return [row_to_dict(row) for row in rows]


def classify_expenses(
    conn: sqlite3.Connection, core: Any, aliases: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    active_items = settings_items(conn)
    expenses = conn.execute(
        """
        SELECT id AS expense_id, name, amount, date
        FROM expense
        WHERE household_id = ?
        ORDER BY id ASC
        """,
        (HOUSEHOLD_ID,),
    ).fetchall()
    classifications: list[dict[str, Any]] = []
    for expense in expenses:
        expense_dict = row_to_dict(expense)
        match = core.classify_product_name(expense_dict["name"], active_items, aliases)
        if match is None:
            raise AssertionError(f"Expense could not be classified: {expense_dict}")
        classifications.append(
            {
                "expense_id": expense_dict["expense_id"],
                "name": expense_dict["name"],
                "amount": expense_dict["amount"],
                "date": expense_dict["date"],
                "canonical_item_id": match["canonical_item_id"],
                "canonical_name": match["canonical_name"],
                "match_type": match["match_type"],
            }
        )
    return classifications


def trend_from_classification(
    core: Any, classifications: list[dict[str, Any]]
) -> dict[str, Any]:
    records = [
        {
            "item_id": item["canonical_item_id"],
            "created_at": item["date"],
            "amount": item["amount"],
        }
        for item in classifications
    ]
    return core.aggregate_purchase_trend(records, edges=[], bucket="month")


class CheckRecorder:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.lines: list[str] = []
        self.failed = 0

    def check(self, name: str, condition: bool, detail: Any) -> bool:
        passed = bool(condition)
        if not passed:
            self.failed += 1
        line = f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}"
        self.lines.append(line)
        print(line)
        self.checks.append({"name": name, "passed": passed, "detail": str(detail)})
        return passed

    def raw(self, line: str) -> None:
        self.lines.append(line)
        print(line)


def run_flow(output_dir: Path) -> dict[str, Any]:
    core = load_identity_core()
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "item_identity_flow.sqlite3"
    run_at = now_local_iso()
    recorder = CheckRecorder()

    conn = create_database(db_path)
    try:
        settings_before = settings_items(conn)
        export_before = export_items(conn)
        purchase_before = core.aggregate_purchase_trend(
            history_records(conn), edges=[], bucket="month"
        )

        november_before = next(
            bucket
            for bucket in purchase_before["buckets"]
            if bucket["period"] == "2026-11"
        )
        raw_november_series = [item["item_id"] for item in november_before["items"]]
        recorder.check(
            "合并前两个空格变体是两条身份序列",
            raw_november_series == [CANONICAL_ITEM_ID, SPACED_SOURCE_ID],
            f"November raw item series: {raw_november_series}",
        )

        untouched_before = {
            item["name"]: item
            for item in export_before
            if item["name"] in {"全麦面包", "鸡蛋"}
        }

        # First merge: source 6908302 -> surviving canonical 6908301.
        core.ensure_merge_allowed([], SPACED_SOURCE_ID, CANONICAL_ITEM_ID)
        moved_history = conn.execute(
            "SELECT COUNT(*) FROM history WHERE item_id = ?", (SPACED_SOURCE_ID,)
        ).fetchone()[0]
        moved_antecedent_rules = conn.execute(
            "SELECT COUNT(*) FROM association WHERE antecedent_id = ?",
            (SPACED_SOURCE_ID,),
        ).fetchone()[0]
        moved_consequent_rules = conn.execute(
            "SELECT COUNT(*) FROM association WHERE consequent_id = ?",
            (SPACED_SOURCE_ID,),
        ).fetchone()[0]

        timestamp = now_local_iso()
        with conn:
            conn.execute(
                "UPDATE history SET item_id = ? WHERE item_id = ?",
                (CANONICAL_ITEM_ID, SPACED_SOURCE_ID),
            )
            for rule in conn.execute(
                "SELECT id, consequent_id FROM association WHERE antecedent_id = ?",
                (SPACED_SOURCE_ID,),
            ).fetchall():
                duplicate = conn.execute(
                    """
                    SELECT id FROM association
                    WHERE antecedent_id = ? AND consequent_id = ?
                    """,
                    (CANONICAL_ITEM_ID, rule["consequent_id"]),
                ).fetchone()
                if duplicate is not None:
                    conn.execute("DELETE FROM association WHERE id = ?", (rule["id"],))
                else:
                    conn.execute(
                        "UPDATE association SET antecedent_id = ? WHERE id = ?",
                        (CANONICAL_ITEM_ID, rule["id"]),
                    )
            for rule in conn.execute(
                "SELECT id, antecedent_id FROM association WHERE consequent_id = ?",
                (SPACED_SOURCE_ID,),
            ).fetchall():
                duplicate = conn.execute(
                    """
                    SELECT id FROM association
                    WHERE antecedent_id = ? AND consequent_id = ?
                    """,
                    (rule["antecedent_id"], CANONICAL_ITEM_ID),
                ).fetchone()
                if duplicate is not None:
                    conn.execute("DELETE FROM association WHERE id = ?", (rule["id"],))
                else:
                    conn.execute(
                        "UPDATE association SET consequent_id = ? WHERE id = ?",
                        (CANONICAL_ITEM_ID, rule["id"]),
                    )

            cursor = conn.execute(
                """
                INSERT INTO item_alias (
                    household_id, target_item_id, source_item_id, source_name,
                    target_name, normalized_source_name, merge_batch_id, reason,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'manual_merge', ?, ?)
                """,
                (
                    HOUSEHOLD_ID,
                    CANONICAL_ITEM_ID,
                    SPACED_SOURCE_ID,
                    "燕麦 牛奶",
                    "燕麦牛奶",
                    core.normalize_product_name("燕麦 牛奶"),
                    BATCH_ID,
                    timestamp,
                    timestamp,
                ),
            )
            alias_id = int(cursor.lastrowid)
            conn.execute("DELETE FROM item WHERE id = ?", (SPACED_SOURCE_ID,))

        settings_after = settings_items(conn)
        export_after = export_items(conn)
        aliases_after = alias_records(conn)
        alias_trace = [alias for alias in aliases_after if alias["id"] == alias_id]
        edges = [
            (alias["source_item_id"], alias["target_item_id"])
            for alias in aliases_after
        ]
        purchase_after = core.aggregate_purchase_trend(
            history_records(conn), edges=edges, bucket="month"
        )
        history_by_item = {
            str(row["item_id"]): row["count"]
            for row in conn.execute(
                "SELECT item_id, COUNT(*) AS count FROM history GROUP BY item_id"
            ).fetchall()
        }
        classifications = classify_expenses(conn, core, aliases_after)
        expense_trend_after = trend_from_classification(core, classifications)

        settings_ids_after = [item["id"] for item in settings_after]
        bread_after = next(
            item for item in settings_after if item["name"] == "全麦面包"
        )
        egg_after = next(item for item in settings_after if item["name"] == "鸡蛋")
        milk_export_after = [
            item for item in export_after if item["name"].replace(" ", "") == "燕麦牛奶"
        ]
        untouched_after = {
            item["name"]: item
            for item in export_after
            if item["name"] in {"全麦面包", "鸡蛋"}
        }

        recorder.check(
            "历史记录全部移动到保留商品",
            moved_history == 3
            and history_by_item.get(str(SPACED_SOURCE_ID), 0) == 0
            and history_by_item.get(str(CANONICAL_ITEM_ID)) == 5,
            f"moved_history={moved_history}",
        )
        recorder.check(
            "关联规则随商品身份迁移",
            moved_antecedent_rules == 1
            and moved_consequent_rules == 0
            and conn.execute(
                "SELECT COUNT(*) FROM association WHERE antecedent_id = ?",
                (SPACED_SOURCE_ID,),
            ).fetchone()[0]
            == 0
            and conn.execute(
                """
                SELECT COUNT(*) FROM association
                WHERE antecedent_id = ? AND consequent_id = ?
                """,
                (CANONICAL_ITEM_ID, BREAD_ITEM_ID),
            ).fetchone()[0]
            == 1,
            f"moved_antecedent_rules={moved_antecedent_rules}",
        )
        recorder.check(
            "保留目标主键且源商品从设置列表消失",
            settings_ids_after == [CANONICAL_ITEM_ID, BREAD_ITEM_ID, EGG_ITEM_ID]
            and CANONICAL_ITEM_ID in settings_ids_after
            and SPACED_SOURCE_ID not in settings_ids_after,
            f"settings_ids={settings_ids_after}",
        )
        recorder.check(
            "未合并商品主键保持不变",
            bread_after["id"] == BREAD_ITEM_ID and egg_after["id"] == EGG_ITEM_ID,
            f"bread={bread_after['id']}, egg={egg_after['id']} remain",
        )
        recorder.check(
            "保留可追溯别名和原始拼写",
            len(alias_trace) == 1
            and alias_trace[0]["source_name"] == "燕麦 牛奶"
            and alias_trace[0]["source_item_id"] == SPACED_SOURCE_ID
            and alias_trace[0]["target_item_id"] == CANONICAL_ITEM_ID
            and alias_trace[0]["normalized_source_name"] == "燕麦牛奶"
            and alias_trace[0]["merge_batch_id"] == BATCH_ID,
            f"alias={alias_trace[0] if alias_trace else None}",
        )
        recorder.check(
            "源商品旧采购记录不再残留",
            history_by_item == {str(CANONICAL_ITEM_ID): 5, str(BREAD_ITEM_ID): 1},
            f"history_by_item={history_by_item}",
        )
        november_after = next(
            bucket
            for bucket in purchase_after["buckets"]
            if bucket["period"] == "2026-11"
        )
        recorder.check(
            "采购趋势合并后不再丢失旧记录",
            november_after["purchase_count"] == 3
            and november_after["total_amount"] == 45.5
            and november_after["items"]
            == [
                {
                    "item_id": CANONICAL_ITEM_ID,
                    "purchase_count": 3,
                    "total_amount": 45.5,
                }
            ],
            f"November={november_after}",
        )
        recorder.check(
            "支出趋势把空格账单归类到同一 canonical",
            len(classifications) == 3
            and all(
                item["canonical_item_id"] == CANONICAL_ITEM_ID
                for item in classifications[:2]
            )
            and classifications[2]["canonical_item_id"] == BREAD_ITEM_ID
            and round(sum(item["amount"] for item in classifications), 2) == 36.4,
            f"classification={classifications}; total=36.4",
        )
        recorder.check(
            "未合并商品导出结果保持不变",
            untouched_before == untouched_after
            and untouched_after["全麦面包"] == {"name": "全麦面包", "category": "烘焙"}
            and untouched_after["鸡蛋"] == {"name": "鸡蛋", "category": "乳品"},
            f"before={untouched_before}; after={untouched_after}",
        )
        recorder.check(
            "合并后导出只保留一个牛奶商品",
            milk_export_after == [{"name": "燕麦牛奶", "category": "乳品"}],
            f"milk_export={milk_export_after}",
        )

        # Reverse merge: canonical 6908301 -> retired alias id 6908302 would
        # add the closing edge of 6908302 -> 6908301 -> 6908302.
        reverse_error = ""
        reverse_cycle: list[int] = []
        try:
            core.ensure_merge_allowed(edges, CANONICAL_ITEM_ID, SPACED_SOURCE_ID)
        except core.ItemIdentityCycleError as exc:
            reverse_error = str(exc)
            reverse_cycle = list(exc.cycle)
        expected_cycle = [SPACED_SOURCE_ID, CANONICAL_ITEM_ID, SPACED_SOURCE_ID]
        expected_reason = (
            "Reversing this merge would create an alias cycle: "
            "6908302 -> 6908301 -> 6908302"
        )
        recorder.check(
            "反向合并形成循环时被拒绝",
            reverse_error == expected_reason and reverse_cycle == expected_cycle,
            reverse_error or "reverse merge was not rejected",
        )

        alias_count_after_reject = conn.execute(
            "SELECT COUNT(*) FROM item_alias"
        ).fetchone()[0]
        canonical_history_count = conn.execute(
            "SELECT COUNT(*) FROM history WHERE item_id = ?",
            (CANONICAL_ITEM_ID,),
        ).fetchone()[0]
        post_reverse_classification = core.classify_product_name(
            "燕麦 牛奶", settings_after, aliases_after
        )
        recorder.check(
            "拒绝循环后图和历史保持不变且自动分类可用",
            alias_count_after_reject == 1
            and edges == [(SPACED_SOURCE_ID, CANONICAL_ITEM_ID)]
            and canonical_history_count == 5
            and post_reverse_classification is not None
            and post_reverse_classification["canonical_item_id"] == CANONICAL_ITEM_ID,
            "alias_count=%s, canonical_history=%s, milk classification=%s"
            % (
                alias_count_after_reject,
                canonical_history_count,
                post_reverse_classification["item_id"]
                if post_reverse_classification
                else None,
            ),
        )

        flow_result = {
            "flow": "商品身份合并与历史别名",
            "run_at": run_at,
            "status": "passed" if recorder.failed == 0 else "failed",
            "household_id": HOUSEHOLD_ID,
            "batch_id": BATCH_ID,
            "items": {
                "canonical": {"id": CANONICAL_ITEM_ID, "name": "燕麦牛奶"},
                "spaced_source": {"id": SPACED_SOURCE_ID, "name": "燕麦 牛奶"},
                "untouched": [
                    {"id": BREAD_ITEM_ID, "name": "全麦面包"},
                    {"id": EGG_ITEM_ID, "name": "鸡蛋"},
                ],
            },
            "merge_counts": {
                "moved_history": moved_history,
                "moved_antecedent_rules": moved_antecedent_rules,
                "moved_consequent_rules": moved_consequent_rules,
            },
            "settings_ids_after": settings_ids_after,
            "settings_before": settings_before,
            "settings_after": settings_after,
            "alias_trace": alias_trace,
            "history_by_item_after": history_by_item,
            "purchase_trend_before": purchase_before,
            "purchase_trend_after": purchase_after,
            "expense_trend_after": expense_trend_after,
            "expense_classification_after": classifications,
            "export_before": export_before,
            "export_after": export_after,
            "reverse_attempt": {
                "requested_edge": {
                    "source_item_id": CANONICAL_ITEM_ID,
                    "target_item_id": SPACED_SOURCE_ID,
                },
                "rejected": bool(reverse_error),
                "reason": reverse_error,
                "cycle": reverse_cycle,
            },
            "checks": recorder.checks,
            "evidence_dir": str(output_dir.relative_to(ROOT))
            if output_dir.is_relative_to(ROOT)
            else str(output_dir),
        }

        write_json(output_dir / "settings_items_before.json", settings_before)
        write_json(output_dir / "settings_items_after.json", settings_after)
        write_json(output_dir / "alias_trace.json", alias_trace)
        write_json(output_dir / "purchase_trend_before.json", purchase_before)
        write_json(output_dir / "purchase_trend_after.json", purchase_after)
        write_json(output_dir / "expense_trend_after.json", expense_trend_after)
        write_json(output_dir / "expense_classification_after.json", classifications)
        write_json(output_dir / "export_before.json", export_before)
        write_json(output_dir / "export_after.json", export_after)
        write_json(output_dir / "reverse_merge.json", flow_result["reverse_attempt"])
        write_json(output_dir / "flow_result.json", flow_result)

        summary = build_markdown_summary(flow_result)
        (output_dir / "flow_summary.md").write_text(summary, encoding="utf-8")

        if recorder.failed == 0:
            recorder.raw("FLOW_OK: 13 checks passed")
            recorder.raw(f"Evidence: {output_dir}")
            recorder.raw(f"Summary: {output_dir / 'flow_summary.md'}")
        else:
            recorder.raw(f"FLOW_FAILED: {recorder.failed} check(s) failed")

        header = [
            "商品身份合并与历史别名 - 端到端 SQLite 流程",
            run_at,
            "",
        ]
        (output_dir / "verification-output.txt").write_text(
            "\n".join(header + recorder.lines) + "\n", encoding="utf-8"
        )
        return flow_result
    finally:
        conn.close()


def build_markdown_summary(result: dict[str, Any]) -> str:
    reverse = result["reverse_attempt"]
    lines = [
        "# 商品身份合并与历史别名流程结果",
        "",
        f"- 运行时间：{result['run_at']}",
        f"- 家庭：暖厨家庭（id={result['household_id']}）",
        f"- 合并批次：`{result['batch_id']}`",
        "- 商品：`燕麦 牛奶`（id=6908302，含空格）→ `燕麦牛奶`（id=6908301）",
        f"- 检查：{sum(1 for check in result['checks'] if check['passed'])}/{len(result['checks'])} 通过",
        "",
        "## 断言",
        "",
    ]
    for check in result["checks"]:
        icon = "✅" if check["passed"] else "❌"
        lines.append(f"- {icon} {check['name']}：`{check['detail']}`")

    trend = result["purchase_trend_after"]
    lines.extend(
        [
            "",
            "## 商品设置与采购趋势核对",
            "",
            f"- 合并后设置中的商品主键：{result['settings_ids_after']}",
            f"- 保留别名：`{result['alias_trace'][0]['source_name']}` "
            f"(source id={result['alias_trace'][0]['source_item_id']}) → "
            f"canonical id={result['alias_trace'][0]['target_item_id']}",
            f"- 移动历史记录：{result['merge_counts']['moved_history']} 条；"
            "源商品剩余历史：0",
            f"- 采购趋势总笔数：{trend['total_purchase_count']}；"
            f"总金额：{trend['total_amount']:.2f}",
        ]
    )
    for bucket in trend["buckets"]:
        item_text = ", ".join(
            f"item {item['item_id']}: {item['purchase_count']} 笔/"
            f"{item['total_amount']:.2f}"
            for item in bucket["items"]
        )
        lines.append(
            f"- {bucket['period']}：{bucket['purchase_count']} 笔，"
            f"{bucket['total_amount']:.2f}（{item_text}）"
        )

    lines.extend(
        [
            "",
            "## 支出趋势与自动分类",
            "",
            "| 账单 | 原始商品名 | 金额 | 分类到 canonical | 匹配方式 |",
            "| --- | --- | ---: | --- | --- |",
        ]
    )
    for item in result["expense_classification_after"]:
        lines.append(
            f"| {item['expense_id']} | {item['name']} | {item['amount']:.2f} | "
            f"{item['canonical_name']}#{item['canonical_item_id']} | "
            f"{item['match_type']} |"
        )

    lines.extend(
        [
            "",
            "## 反向合并",
            "",
            f"- 结果：{'已拒绝' if reverse['rejected'] else '未拒绝'}",
            f"- 原因：{reverse['reason']}",
            f"- 环路径：{' -> '.join(str(node) for node in reverse['cycle'])}",
            "- 拒绝后别名表仍只有第一条正向边，历史与设置未被回写破坏；"
            "自动分类仍将空格拼写解析到 canonical。",
            "",
            "## 证据文件",
            "",
            "- `flow_result.json`",
            "- `settings_items_after.json`",
            "- `alias_trace.json`",
            "- `purchase_trend_after.json`",
            "- `expense_trend_after.json`",
            "- `export_before.json` / `export_after.json`",
            "- `item_identity_flow.sqlite3`",
            "- `verification-output.txt`",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for JSON, Markdown and SQLite evidence.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = run_flow(args.output_dir)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
