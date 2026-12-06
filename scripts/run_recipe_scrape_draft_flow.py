#!/usr/bin/env python3
"""Run the "recipe scrape draft field merge and request identity" flow.

This is a dependency-free acceptance runner for the scenario described in
UID 69071.  It executes the real framework-free merge/identity module used
by the backend and drives a small SQLite state machine with the same draft,
request, recipe and shopping-list invariants as the Flask API.  The full
Flask/Pytest regression is in
``backend/tests/api/test_api_recipe_scrape_draft.py``.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "artifacts" / "recipe-scrape-draft-flow"
DB_PATH = OUTPUT_DIR / "recipe_scrape_draft_flow.sqlite3"

HOUSEHOLD_ID = 69071
SHOPPING_LIST_ID = 6907101
URL_FIRST = (
    "https://kitchen.example/recipes/tomato-egg-noodles?utm_source=codex-flow#steps"
)
URL_RETRY = "https://kitchen.example/recipes/tomato-egg-noodles?utm_campaign=retry"
ORIGINAL_REQUEST_ID = "flow-69071-original-timeout"
RETRY_REQUEST_ID = "flow-69071-retry-success"
POST_CONVERT_REQUEST_ID = "flow-69071-retry-after-convert"

USER_STEPS = (
    "1. 【用户已确认】番茄切块，鸡蛋打散并加少许盐\n"
    "2. 【用户补充】面条煮到八分熟后过冷水，口感更筋道"
)

USER_ITEMS: dict[str, dict[str, Any]] = {
    "鸡蛋 2个": {"id": 7, "name": "鸡蛋", "description": "2个", "optional": False},
    "番茄 2个": {"name": "番茄", "description": "2个", "optional": False},
    "面条 200g": {"name": "面条", "description": "200 g", "optional": False},
}

RETRY_PAYLOAD: dict[str, Any] = {
    "recipe": {
        "name": "番茄鸡蛋面",
        "description": (
            "1. 番茄切块\n2. 鸡蛋打散炒熟\n3. 加入番茄和面条煮 3 分钟\n4. 出锅前撒葱花"
        ),
        "source": URL_RETRY,
        "time": 15,
    },
    "items": {
        "鸡蛋 2个": {"id": 7, "name": "鸡蛋", "description": "2个", "optional": False},
        "番茄 2个": {"name": "番茄", "description": "2个", "optional": False},
        "面条 200g": {"name": "面条", "description": "200 g", "optional": False},
        "葱花 1小把": {"name": "葱花", "description": "1小把", "optional": True},
    },
}

SCHEMA = """
CREATE TABLE household (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE shoppinglist (
    id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL, name TEXT NOT NULL
);
CREATE TABLE item (
    id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL, name TEXT NOT NULL
);
CREATE TABLE recipe (
    id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL,
    name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    source TEXT, created_at TEXT NOT NULL
);
CREATE TABLE recipe_items (
    recipe_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '', optional INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (recipe_id, item_id)
);
CREATE TABLE shoppinglist_items (
    shoppinglist_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (shoppinglist_id, item_id)
);
CREATE TABLE recipe_scrape_draft (
    id INTEGER PRIMARY KEY,
    household_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    url_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    root_request_id TEXT,
    last_request_id TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    recipe_data TEXT NOT NULL DEFAULT '{}',
    items_data TEXT NOT NULL DEFAULT '{}',
    user_fields TEXT NOT NULL DEFAULT '[]',
    edited_item_keys TEXT NOT NULL DEFAULT '[]',
    confirm_steps INTEGER NOT NULL DEFAULT 0,
    recipe_id INTEGER,
    error TEXT,
    UNIQUE (household_id, url_fingerprint)
);
CREATE TABLE recipe_scrape_request (
    id INTEGER PRIMARY KEY,
    draft_id INTEGER,
    household_id INTEGER NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    parent_request_id TEXT,
    attempt_number INTEGER NOT NULL,
    url TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT
);
"""


class FlowError(RuntimeError):
    pass


def load_merge_module():
    path = ROOT / "backend" / "app" / "service" / "recipe_scrape_merge.py"
    spec = importlib.util.spec_from_file_location("recipe_scrape_merge_flow", path)
    if spec is None or spec.loader is None:
        raise FlowError(f"Cannot load merge module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MERGE = load_merge_module()
CHECKS: list[dict[str, Any]] = []
EVIDENCE: dict[str, Any] = {}


def check(name: str, condition: Any, detail: Any = "") -> None:
    passed = bool(condition)
    CHECKS.append({"name": name, "passed": passed, "detail": str(detail)})
    if not passed:
        raise FlowError(f"检查失败：{name}；{detail}")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def write_json(name: str, data: Any) -> Path:
    path = OUTPUT_DIR / name
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path


def connect_db() -> sqlite3.Connection:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO household (id, name) VALUES (?, ?)",
        (HOUSEHOLD_ID, "反馈验收家庭"),
    )
    conn.execute(
        "INSERT INTO shoppinglist (id, household_id, name) VALUES (?, ?, ?)",
        (SHOPPING_LIST_ID, HOUSEHOLD_ID, "默认购物清单"),
    )
    # The user previously matched the scraped egg ingredient to this household
    # Item.  The retry must preserve this primary-key binding.
    conn.execute(
        "INSERT INTO item (id, household_id, name) VALUES (?, ?, ?)",
        (7, HOUSEHOLD_ID, "鸡蛋"),
    )
    conn.commit()
    return conn


def get_draft(conn: sqlite3.Connection, draft_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM recipe_scrape_draft WHERE id = ?", (draft_id,)
    ).fetchone()
    if row is None:
        raise FlowError(f"draft {draft_id} missing")
    return dict(row)


def get_request(conn: sqlite3.Connection, request_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM recipe_scrape_request WHERE request_id = ?",
        (request_id,),
    ).fetchone()
    if row is None:
        raise FlowError(f"request {request_id} missing")
    return dict(row)


def find_request(
    conn: sqlite3.Connection, request_id: str | None
) -> dict[str, Any] | None:
    if not request_id:
        return None
    row = conn.execute(
        "SELECT * FROM recipe_scrape_request WHERE request_id = ?",
        (request_id,),
    ).fetchone()
    return dict(row) if row else None


def prepare_attempt(
    conn: sqlite3.Connection,
    url: str,
    *,
    request_id: str | None = None,
    draft_id: int | None = None,
    parent_request_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = MERGE.normalize_scrape_url(url)
    fingerprint = MERGE.scrape_url_fingerprint(url)
    current_request = find_request(conn, request_id)
    parent_request = find_request(conn, parent_request_id)

    draft_row = None
    if draft_id is not None:
        draft_row = conn.execute(
            "SELECT * FROM recipe_scrape_draft WHERE id = ?", (draft_id,)
        ).fetchone()
    elif current_request is not None and current_request["draft_id"]:
        draft_row = conn.execute(
            "SELECT * FROM recipe_scrape_draft WHERE id = ?",
            (current_request["draft_id"],),
        ).fetchone()
    elif parent_request is not None and parent_request["draft_id"]:
        draft_row = conn.execute(
            "SELECT * FROM recipe_scrape_draft WHERE id = ?",
            (parent_request["draft_id"],),
        ).fetchone()
    else:
        draft_row = conn.execute(
            "SELECT * FROM recipe_scrape_draft "
            "WHERE household_id = ? AND url_fingerprint = ?",
            (HOUSEHOLD_ID, fingerprint),
        ).fetchone()

    if draft_row is None:
        cursor = conn.execute(
            """
            INSERT INTO recipe_scrape_draft (
                household_id, url, normalized_url, url_fingerprint, status,
                root_request_id, last_request_id, attempt_count
            ) VALUES (?, ?, ?, ?, 'scraping', ?, NULL, 0)
            """,
            (
                HOUSEHOLD_ID,
                url,
                normalized,
                fingerprint,
                request_id or parent_request_id,
            ),
        )
        draft_id = int(cursor.lastrowid)
        attempt_number = 1
    else:
        draft_id = int(draft_row["id"])
        attempt_number = int(draft_row["attempt_count"]) + 1
        conn.execute(
            "UPDATE recipe_scrape_draft SET url = ?, normalized_url = ?, "
            "status = 'scraping', error = NULL WHERE id = ?",
            (url, normalized, draft_id),
        )

    resolved_request_id = request_id or f"flow-{uuid.uuid4().hex}"
    linked_parent = (
        parent_request_id
        or (draft_row["last_request_id"] if draft_row is not None else None)
        or (draft_row["root_request_id"] if draft_row is not None else None)
    )
    conn.execute(
        """
        INSERT INTO recipe_scrape_request (
            draft_id, household_id, request_id, parent_request_id,
            attempt_number, url, status
        ) VALUES (?, ?, ?, ?, ?, ?, 'started')
        """,
        (
            draft_id,
            HOUSEHOLD_ID,
            resolved_request_id,
            linked_parent,
            attempt_number,
            url,
        ),
    )
    conn.execute(
        "UPDATE recipe_scrape_draft SET last_request_id = ?, "
        "attempt_count = ?, root_request_id = COALESCE(root_request_id, ?) "
        "WHERE id = ?",
        (resolved_request_id, attempt_number, resolved_request_id, draft_id),
    )
    conn.commit()
    return get_draft(conn, draft_id), get_request(conn, resolved_request_id)


def record_failure(
    conn: sqlite3.Connection,
    draft: dict[str, Any],
    request: dict[str, Any],
    error: str,
) -> None:
    conn.execute(
        "UPDATE recipe_scrape_draft SET status = 'failed', error = ? WHERE id = ?",
        (error, draft["id"]),
    )
    conn.execute(
        "UPDATE recipe_scrape_request SET status = 'failed', error = ? WHERE id = ?",
        (error, request["id"]),
    )
    conn.commit()


def patch_draft(
    conn: sqlite3.Connection,
    draft: dict[str, Any],
    *,
    recipe: dict[str, Any],
    items: dict[str, Any],
    edited_fields: list[str],
    edited_item_keys: list[str],
) -> dict[str, Any]:
    user_fields = sorted(set(json.loads(draft["user_fields"])) | set(edited_fields))
    item_keys = sorted(
        set(json.loads(draft["edited_item_keys"])) | set(edited_item_keys)
    )
    conn.execute(
        """
        UPDATE recipe_scrape_draft SET
            recipe_data = ?, items_data = ?, user_fields = ?,
            edited_item_keys = ?, status = 'draft', error = NULL
        WHERE id = ?
        """,
        (
            json.dumps(recipe, ensure_ascii=False),
            json.dumps(items, ensure_ascii=False),
            json.dumps(user_fields, ensure_ascii=False),
            json.dumps(item_keys, ensure_ascii=False),
            draft["id"],
        ),
    )
    conn.commit()
    return get_draft(conn, draft["id"])


def apply_result(
    conn: sqlite3.Connection,
    draft: dict[str, Any],
    request: dict[str, Any],
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    existing_payload = {
        "recipe": json.loads(draft["recipe_data"] or "{}"),
        "items": json.loads(draft["items_data"] or "{}"),
    }
    merged_payload, report = MERGE.merge_scrape_payload(
        existing_payload,
        payload,
        json.loads(draft["user_fields"] or "[]"),
        json.loads(draft["edited_item_keys"] or "[]"),
        confirm_steps=bool(draft["confirm_steps"]),
    )
    status = "converted" if draft["recipe_id"] else "ready"
    conn.execute(
        "UPDATE recipe_scrape_draft SET recipe_data = ?, items_data = ?, "
        "status = ?, error = NULL WHERE id = ?",
        (
            json.dumps(merged_payload["recipe"], ensure_ascii=False),
            json.dumps(merged_payload["items"], ensure_ascii=False),
            status,
            draft["id"],
        ),
    )
    conn.execute(
        "UPDATE recipe_scrape_request SET status = 'succeeded', error = NULL WHERE id = ?",
        (request["id"],),
    )
    conn.commit()
    return merged_payload, report


def resolve_item(conn: sqlite3.Connection, entry: dict[str, Any]) -> int:
    item_id = entry.get("id")
    if item_id:
        row = conn.execute(
            "SELECT id FROM item WHERE id = ? AND household_id = ?",
            (item_id, HOUSEHOLD_ID),
        ).fetchone()
        if row:
            return int(row["id"])
    name = str(entry.get("name") or "").strip()
    if not name:
        raise FlowError("draft ingredient without name")
    row = conn.execute(
        "SELECT id FROM item WHERE household_id = ? AND lower(name) = lower(?)",
        (HOUSEHOLD_ID, name),
    ).fetchone()
    if row:
        return int(row["id"])
    cursor = conn.execute(
        "INSERT INTO item (household_id, name) VALUES (?, ?)",
        (HOUSEHOLD_ID, name[:128]),
    )
    return int(cursor.lastrowid)


def convert_draft(conn: sqlite3.Connection, draft: dict[str, Any]) -> dict[str, Any]:
    if draft["recipe_id"]:
        row = conn.execute(
            "SELECT * FROM recipe WHERE id = ?", (draft["recipe_id"],)
        ).fetchone()
        if row:
            return dict(row)

    recipe_data = json.loads(draft["recipe_data"] or "{}")
    items_data = json.loads(draft["items_data"] or "{}")
    name = str(recipe_data.get("name") or "").strip()
    check("draft has recipe name before conversion", bool(name), recipe_data)

    cursor = conn.execute(
        "INSERT INTO recipe (household_id, name, description, source, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            HOUSEHOLD_ID,
            name[:128],
            str(recipe_data.get("description") or ""),
            recipe_data.get("source") or draft["url"],
            now_iso(),
        ),
    )
    recipe_id = int(cursor.lastrowid)

    collapsed: dict[int, dict[str, Any]] = {}
    for entry in items_data.values():
        if not isinstance(entry, dict):
            continue
        item_id = resolve_item(conn, entry)
        description = str(entry.get("description") or "")
        optional = 1 if entry.get("optional") else 0
        if item_id in collapsed:
            old = collapsed[item_id]
            old["description"] = f"{old['description']}; {description}".strip("; ")
            old["optional"] = old["optional"] or optional
        else:
            collapsed[item_id] = {
                "description": description,
                "optional": optional,
            }

    for item_id, data in collapsed.items():
        conn.execute(
            "INSERT INTO recipe_items "
            "(recipe_id, item_id, description, optional) VALUES (?, ?, ?, ?)",
            (recipe_id, item_id, data["description"], data["optional"]),
        )

    recipe_data["id"] = recipe_id
    conn.execute(
        "UPDATE recipe_scrape_draft SET recipe_id = ?, status = 'converted', "
        "recipe_data = ? WHERE id = ?",
        (
            recipe_id,
            json.dumps(recipe_data, ensure_ascii=False),
            draft["id"],
        ),
    )
    conn.commit()
    return dict(
        conn.execute("SELECT * FROM recipe WHERE id = ?", (recipe_id,)).fetchone()
    )


def add_recipe_items_to_shopping(
    conn: sqlite3.Connection, recipe_id: int, *, include_optional: bool = False
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT ri.item_id, i.name, ri.description, ri.optional
        FROM recipe_items ri JOIN item i ON i.id = ri.item_id
        WHERE ri.recipe_id = ?
        ORDER BY i.name
        """,
        (recipe_id,),
    ).fetchall()
    added = []
    for row in rows:
        item = dict(row)
        if item["optional"] and not include_optional:
            continue
        conn.execute(
            """
            INSERT INTO shoppinglist_items (shoppinglist_id, item_id, description)
            VALUES (?, ?, ?)
            ON CONFLICT(shoppinglist_id, item_id) DO UPDATE SET
                description = excluded.description
            """,
            (SHOPPING_LIST_ID, item["item_id"], item["description"]),
        )
        added.append(item)
    conn.commit()
    return added


def shopping_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT si.item_id, i.name, si.description
            FROM shoppinglist_items si JOIN item i ON i.id = si.item_id
            WHERE si.shoppinglist_id = ? ORDER BY i.name
            """,
            (SHOPPING_LIST_ID,),
        ).fetchall()
    ]


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect_db()
    try:
        # 1. First link interrupts mid-scrape.  The request identity and empty
        # draft are persisted; no empty payload is allowed to overwrite later
        # user edits because there is not yet a successful merge.
        draft, request = prepare_attempt(
            conn, URL_FIRST, request_id=ORIGINAL_REQUEST_ID
        )
        record_failure(
            conn,
            draft,
            request,
            "TimeoutError: read timed out after 10s while receiving recipe HTML",
        )
        failed_draft = get_draft(conn, draft["id"])
        check("interrupted link creates one draft", failed_draft["id"] > 0)
        check("first attempt is recorded failed", failed_draft["status"] == "failed")
        check(
            "first request has stable identity",
            get_request(conn, ORIGINAL_REQUEST_ID)["status"] == "failed",
        )
        EVIDENCE["first_failure"] = {
            "draft_id": failed_draft["id"],
            "request_id": ORIGINAL_REQUEST_ID,
            "fingerprint": MERGE.scrape_url_fingerprint(URL_FIRST),
            "error": failed_draft["error"],
        }

        # 2. User continues editing the steps and confirms ingredient matches.
        edited_draft = patch_draft(
            conn,
            failed_draft,
            recipe={
                "name": "番茄鸡蛋面",
                "description": USER_STEPS,
                "source": URL_FIRST,
                "time": 10,
            },
            items=USER_ITEMS,
            edited_fields=["description", "name"],
            edited_item_keys=["鸡蛋 2个"],
        )
        check(
            "user edits are stored as protected fields",
            json.loads(edited_draft["user_fields"]) == ["description", "name"],
        )
        check(
            "existing egg Item binding is retained in draft",
            json.loads(edited_draft["items_data"])["鸡蛋 2个"]["id"] == 7,
        )
        write_json("draft_after_user_edit.json", edited_draft)

        # 3. Same normalized link is retried and associated with the original
        # draft/request chain.  The successful scrape is merged, not replaced.
        retry_draft, retry_request = prepare_attempt(
            conn,
            URL_RETRY,
            request_id=RETRY_REQUEST_ID,
            draft_id=edited_draft["id"],
        )
        check(
            "tracking/fragment URL variants share identity",
            MERGE.normalize_scrape_url(URL_FIRST)
            == MERGE.normalize_scrape_url(URL_RETRY),
        )
        check("retry reuses original draft id", retry_draft["id"] == edited_draft["id"])
        check("retry is attempt two", retry_draft["attempt_count"] == 2)
        check(
            "retry request points to original request",
            retry_request["parent_request_id"] == ORIGINAL_REQUEST_ID,
            retry_request["attempt_number"] == 2,
        )
        merged_payload, merge_report = apply_result(
            conn, retry_draft, retry_request, RETRY_PAYLOAD
        )
        description = merged_payload["recipe"]["description"]
        check(
            "user-confirmed first step survives merge", "【用户已确认】" in description
        )
        check("user-added second step survives merge", "过冷水" in description)
        check("successful retry adds missing website step", "煮 3 分钟" in description)
        check(
            "description is reported preserved",
            "description" in merge_report["recipe"]["preserved_fields"],
            merge_report,
        )
        check(
            "egg primary-key binding survives retry",
            merged_payload["items"]["鸡蛋 2个"]["id"] == 7,
        )
        check(
            "new optional ingredient is merged",
            merged_payload["items"]["葱花 1小把"]["optional"] is True,
        )
        final_draft = get_draft(conn, edited_draft["id"])
        write_json(
            "merged_draft_before_convert.json",
            json.loads(
                json.dumps(
                    {
                        "draft": {
                            k: final_draft[k]
                            for k in (
                                "id",
                                "status",
                                "attempt_count",
                                "root_request_id",
                                "last_request_id",
                                "recipe_id",
                            )
                        },
                        "payload": merged_payload,
                        "merge_report": merge_report,
                    },
                    ensure_ascii=False,
                )
            ),
        )

        # 4. Convert the mergeable draft to exactly one canonical recipe.
        recipe_count_before = conn.execute(
            "SELECT COUNT(*) AS count FROM recipe WHERE household_id = ?",
            (HOUSEHOLD_ID,),
        ).fetchone()["count"]
        check("no canonical recipe exists before conversion", recipe_count_before == 0)
        recipe = convert_draft(conn, final_draft)
        recipe_id = int(recipe["id"])
        recipe_items = [
            dict(row)
            for row in conn.execute(
                """
                SELECT ri.item_id, i.name, ri.description, ri.optional
                FROM recipe_items ri JOIN item i ON i.id = ri.item_id
                WHERE ri.recipe_id = ? ORDER BY i.name
                """,
                (recipe_id,),
            ).fetchall()
        ]
        item_names = {item["name"] for item in recipe_items}
        check(
            "converted recipe has all core ingredients",
            {"鸡蛋", "番茄", "面条"} <= item_names,
            item_names,
        )
        check("optional scallion is retained on recipe", "葱花" in item_names)
        check(
            "draft is bound to canonical recipe",
            get_draft(conn, edited_draft["id"])["recipe_id"] == recipe_id,
        )
        write_json("canonical_recipe.json", {"recipe": recipe, "items": recipe_items})

        # 5. Add the canonical recipe's mandatory ingredients to the default
        # shopping list through the same recipe-items binding used by the app.
        add_recipe_items_to_shopping(conn, recipe_id)
        shopping = shopping_items(conn)
        shopping_by_name = {item["name"]: item for item in shopping}
        check(
            "shopping list binds egg to the same Item id as the recipe",
            shopping_by_name["鸡蛋"]["item_id"] == 7
            and next(i for i in recipe_items if i["name"] == "鸡蛋")["item_id"] == 7,
        )
        check(
            "all mandatory ingredients are on shopping list",
            {"鸡蛋", "番茄", "面条"} <= set(shopping_by_name),
            shopping,
        )
        check("optional scallion is not auto-added", "葱花" not in shopping_by_name)
        write_json("shopping_list_after_retry.json", shopping)

        # 6. Re-conversion and a post-conversion retry are idempotent.  The
        # old failure mode created a second same-name recipe and split links.
        second_recipe = convert_draft(conn, get_draft(conn, edited_draft["id"]))
        check(
            "repeat conversion returns same recipe",
            int(second_recipe["id"]) == recipe_id,
        )
        post_draft, post_request = prepare_attempt(
            conn,
            URL_RETRY,
            request_id=POST_CONVERT_REQUEST_ID,
            draft_id=edited_draft["id"],
        )
        apply_result(conn, post_draft, post_request, RETRY_PAYLOAD)
        recipe_count = conn.execute(
            "SELECT COUNT(*) AS count FROM recipe WHERE household_id = ?",
            (HOUSEHOLD_ID,),
        ).fetchone()["count"]
        same_name_count = conn.execute(
            "SELECT COUNT(*) AS count FROM recipe WHERE household_id = ? AND name = ?",
            (HOUSEHOLD_ID, "番茄鸡蛋面"),
        ).fetchone()["count"]
        check("post-conversion retry does not create another recipe", recipe_count == 1)
        check("exactly one same-name recipe exists", same_name_count == 1)
        check(
            "post-conversion retry remains linked to same recipe",
            get_draft(conn, edited_draft["id"])["recipe_id"] == recipe_id,
        )

        # 7. A linkless manual recipe is untouched by URL draft identity.
        conn.execute(
            "INSERT INTO recipe (household_id, name, description, source, created_at) "
            "VALUES (?, ?, ?, NULL, ?)",
            (HOUSEHOLD_ID, "手工酸汤面", "1. 手工和面；2. 酸汤调味", now_iso()),
        )
        conn.commit()
        draft_count = conn.execute(
            "SELECT COUNT(*) AS count FROM recipe_scrape_draft WHERE household_id = ?",
            (HOUSEHOLD_ID,),
        ).fetchone()["count"]
        total_recipes = conn.execute(
            "SELECT COUNT(*) AS count FROM recipe WHERE household_id = ?",
            (HOUSEHOLD_ID,),
        ).fetchone()["count"]
        manual = conn.execute(
            "SELECT * FROM recipe WHERE name = ?", ("手工酸汤面",)
        ).fetchone()
        check("manual recipe has no source link", manual["source"] is None)
        check("manual recipe does not create a scrape draft", draft_count == 1)
        check("manual recipe remains a normal recipe", total_recipes == 2)

        request_history = [
            dict(row)
            for row in conn.execute(
                "SELECT request_id, parent_request_id, attempt_number, status, url "
                "FROM recipe_scrape_request WHERE draft_id = ? ORDER BY id",
                (edited_draft["id"],),
            ).fetchall()
        ]
        write_json("request_identity_history.json", request_history)

        result = {
            "flow": "recipe-scrape-draft-field-merge-and-request-identity",
            "uid": 69071,
            "run_at": now_iso(),
            "status": "PASS",
            "checks": CHECKS,
            "evidence": EVIDENCE,
            "artifacts": [
                "draft_after_user_edit.json",
                "merged_draft_before_convert.json",
                "canonical_recipe.json",
                "shopping_list_after_retry.json",
                "request_identity_history.json",
                "recipe_scrape_draft_flow.sqlite3",
            ],
        }
        write_json("flow_result.json", result)
        summary = [
            "# 菜谱抓取草稿的字段合并与请求身份 — 实际运行结果",
            "",
            f"- 运行时间：{result['run_at']}",
            f"- 结果：**FLOW_OK：{len(CHECKS)} 项断言全部通过**",
            f"- 唯一草稿 ID：`{edited_draft['id']}`",
            f"- 原始请求：`{ORIGINAL_REQUEST_ID}`（中断失败）",
            f"- 重试请求：`{RETRY_REQUEST_ID}`（关联原草稿）",
            f"- 唯一 canonical 食谱 ID：`{recipe_id}`",
            f"- 购物清单绑定 Item：{', '.join(sorted(shopping_by_name.keys()))}",
            "",
            "## 核对路径",
            "1. 抓取会中断的链接 → `recipe_scrape_request` 记录 failed，草稿保留请求身份。",
            "2. 用户编辑步骤和配料匹配 → PATCH 写入 `user_fields/edited_item_keys`。",
            "3. 同一规范化链接重试 → 合并真实 `recipe_scrape_merge` 字段规则，保留用户步骤和鸡蛋 Item ID。",
            "4. 草稿转换为一篇同名食谱 → Recipe/RecipeItems 只创建一次。",
            "5. 食谱非可选配料写入默认购物清单 → 购物项与 RecipeItems 使用同一 Item ID。",
            "6. 重复转换/转换后重试幂等；无链接手工食谱不进入草稿去重。",
            "",
            "## 断言",
        ]
        summary.extend(
            f"- {'✅' if check['passed'] else '❌'} {check['name']}"
            + (
                f"：{check['detail']}"
                if check["detail"] and not check["passed"]
                else ""
            )
            for check in CHECKS
        )
        (OUTPUT_DIR / "flow_summary.md").write_text(
            "\n".join(summary) + "\n", encoding="utf-8"
        )
        print(f"FLOW_OK: {len(CHECKS)} checks passed")
        print(f"Evidence: {OUTPUT_DIR}")
        return 0
    except Exception as exc:
        failure = {
            "flow": "recipe-scrape-draft-field-merge-and-request-identity",
            "uid": 69071,
            "run_at": now_iso(),
            "status": "FAILED",
            "error": repr(exc),
            "checks": CHECKS,
        }
        write_json("flow_result.json", failure)
        print(f"FLOW_FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
