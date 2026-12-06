#!/usr/bin/env python3
"""Run the “周计划餐次替换与购物数量同步” acceptance flow.

The script drives the framework-independent domain engine in
``backend/app/util/weekly_plan_sync.py`` through the exact scenario described
by the task:

* a household has a W50 weekly plan with recipe A on Wednesday 2026-12-09;
* the user replaces that one meal with recipe B (same date slot, reference
  swapped, revision bumped);
* quantities are reconciled: A-only ingredients disappear, A's shared
  quantities are replaced by B's, other week slots stay, and the user's
  manually added items (including overlapping 番茄) are preserved;
* a second phone re-reads the shopping list in the same week and sees the
  reconciled quantities;
* after the overnight cross-week boundary (Sun 2026-12-13 -> Mon 2026-12-14,
  W50 -> W51), the versioned same-week merge excludes the previous week's
  stale records, while the legacy union merge is shown to reproduce the
  reported contamination;
* an explicit history re-read of W50 on the second device returns the
  post-replacement recipe B state.

Evidence is written to ``artifacts/weekly-plan-meal-replacement-sync/`` and
the process prints ``FLOW_OK: N checks passed`` on success.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "artifacts" / "weekly-plan-meal-replacement-sync"
DB_PATH = OUTPUT_DIR / "weekly_plan_replacement_flow.sqlite3"
MODULE_PATH = ROOT / "backend" / "app" / "util" / "weekly_plan_sync.py"

HOUSEHOLD_ID = 69053
SHOPPINGLIST_ID = 9053
TIMEZONE = "Asia/Shanghai"
SH_TZ = timezone(timedelta(hours=8))

W50 = "2026-W50"
W51 = "2026-W51"
REPLACE_DATE = date(2026, 12, 9)      # Wednesday of W50
FRIDAY = date(2026, 12, 11)
SATURDAY = date(2026, 12, 12)
NEXT_MONDAY = date(2026, 12, 14)      # first day of W51
CROSS_AT = datetime(2026, 12, 14, 0, 5, tzinfo=SH_TZ)
REPLACE_AT = datetime(2026, 12, 9, 18, 30, tzinfo=SH_TZ)

RECIPE_A = 101
RECIPE_B = 102
RECIPE_C = 103
RECIPE_D = 104
RECIPE_E = 105


def load_engine():
    spec = importlib.util.spec_from_file_location("weekly_plan_sync_flow", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


wps = load_engine()


class FlowFailure(RuntimeError):
    pass


CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str) -> bool:
    CHECKS.append((name, bool(ok), detail))
    marker = "[PASS]" if ok else "[FAIL]"
    print(f"  {marker} {name}: {detail}")
    return bool(ok)


def write_json(name: str, data: Any) -> Path:
    path = OUTPUT_DIR / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    return path


def line_map(lines) -> dict[str, str]:
    return {line.name: line.description for line in lines}


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    store = wps.WeeklyPlanSyncStore(conn)
    store.init_household(HOUSEHOLD_ID, name="暖居家庭", timezone=TIMEZONE,
                         shoppinglist_id=SHOPPINGLIST_ID)

    # -- Recipe catalogue -------------------------------------------------
    recipes = [
        wps.RecipeSeed(
            RECIPE_A, "番茄牛腩饭",
            (
                wps.IngredientSeed(201, "牛腩", "500 g"),
                wps.IngredientSeed(202, "番茄", "4 个"),
                wps.IngredientSeed(203, "洋葱", "1 个"),
                wps.IngredientSeed(204, "大米", "200 g"),
            ),
            yields=2,
        ),
        wps.RecipeSeed(
            RECIPE_B, "奶油蘑菇鸡",
            (
                wps.IngredientSeed(205, "鸡胸肉", "400 g"),
                wps.IngredientSeed(206, "蘑菇", "250 g"),
                wps.IngredientSeed(207, "奶油", "200 ml"),
                wps.IngredientSeed(203, "洋葱", "2 个"),
                wps.IngredientSeed(204, "大米", "300 g"),
            ),
            yields=2,
        ),
        wps.RecipeSeed(
            RECIPE_C, "清炒时蔬",
            (
                wps.IngredientSeed(208, "西兰花", "300 g"),
                wps.IngredientSeed(209, "大蒜", "2 个"),
            ),
        ),
        wps.RecipeSeed(
            RECIPE_D, "洋葱炒蛋",
            (
                wps.IngredientSeed(203, "洋葱", "2 个"),
                wps.IngredientSeed(210, "鸡蛋", "4 个"),
            ),
        ),
        wps.RecipeSeed(
            RECIPE_E, "周一汤面",
            (
                wps.IngredientSeed(211, "面条", "300 g"),
                wps.IngredientSeed(212, "青菜", "200 g"),
            ),
        ),
    ]
    for recipe in recipes:
        store.seed_recipe(HOUSEHOLD_ID, recipe)

    # -- Week anchoring ----------------------------------------------------
    print("== 0. 周版本锚点（时区 Asia/Shanghai） ==")
    check(
        "week-key-anchors",
        wps.iso_week_key(date(2026, 12, 7)) == W50
        and wps.iso_week_key(REPLACE_DATE) == W50
        and wps.iso_week_key(NEXT_MONDAY) == W51
        and wps.week_key_for_instant("2026-12-13T23:59:00+08:00") == W50
        and wps.week_key_for_instant(CROSS_AT) == W51,
        "2026-12-07(周一)=2026-W50；12-09 周三在 W50；"
        "2026-12-13 23:59 仍 W50，2026-12-14 00:05 进入 W51",
    )

    # -- Seed the W50 weekly plan + manual add-ons -------------------------
    print("== 1. 建立 W50 周计划（周三=食谱 A）与手工加购项 ==")
    store.create_slot(HOUSEHOLD_ID, REPLACE_DATE, RECIPE_A, actor="phone-1/alice",
                      at=datetime(2026, 12, 9, 12, 0, tzinfo=SH_TZ))
    store.create_slot(HOUSEHOLD_ID, FRIDAY, RECIPE_C, actor="phone-1/alice")
    store.create_slot(HOUSEHOLD_ID, SATURDAY, RECIPE_D, actor="phone-1/alice")
    store.add_manual_item(HOUSEHOLD_ID, SHOPPINGLIST_ID, 301, "洗衣液", "1 瓶",
                          created_by="phone-1/alice")
    store.add_manual_item(HOUSEHOLD_ID, SHOPPINGLIST_ID, 202, "番茄", "2 个",
                          created_by="phone-1/bob")

    page_before = store.plan_page(HOUSEHOLD_ID, W50)
    view_before_server = store.shopping_list_view(HOUSEHOLD_ID, SHOPPINGLIST_ID, W50)
    write_json("weekly_plan_page_w50_before.json", page_before)
    write_json("shopping_list_w50_before_server.json", view_before_server)
    before_map = {item["name"]: item["description"] for item in view_before_server["items"]}
    check(
        "seed-a-quantities-attached",
        before_map.get("牛腩") == "500 g"
        and before_map.get("番茄") == "6 个"   # A 4 + 手工 2
        and before_map.get("洋葱") == "3 个"   # A 1 + 周六 D 2
        and before_map.get("大米") == "200 g"
        and before_map.get("洗衣液") == "1 瓶",
        f"替换前购物清单: {json.dumps(before_map, ensure_ascii=False, sort_keys=True)}",
    )

    # -- Second phone initial read (A-era cache) ----------------------------
    print("== 2. 第二台手机 phone-2 首次读取 W50（A 版本缓存） ==")
    phone2 = wps.DeviceClient("phone-2/bob")
    phone2.set_current_week(W50)
    pull_before = phone2.pull(store, HOUSEHOLD_ID, SHOPPINGLIST_ID, W50)
    device_before_map = line_map(phone2.shopping_list(W50))
    stale_w50_a_records = list(phone2.merged_records)
    check(
        "device2-initial-a-snapshot",
        pull_before.accepted_version == 3
        and any(r.item_name == "牛腩" and r.description == "500 g" for r in stale_w50_a_records)
        and device_before_map.get("牛腩") == "500 g"
        and device_before_map.get("番茄") == "6 个",
        f"phone-2 首次读取版本 v{pull_before.accepted_version}，"
        f"缓存含 A 的牛腩 500 g；清单 {json.dumps(device_before_map, ensure_ascii=False, sort_keys=True)}",
    )

    # -- Perform the one meal replacement ----------------------------------
    print("== 3. 执行一次周计划餐次替换：2026-12-09 食谱 A -> B ==")
    replacement = store.replace_slot(
        HOUSEHOLD_ID, REPLACE_DATE, RECIPE_B,
        actor="phone-1/alice", at=REPLACE_AT,
    )
    write_json("replacement_result.json", replacement)
    check(
        "replace-reference-swapped",
        replacement["old_recipe_id"] == RECIPE_A
        and replacement["new_recipe_id"] == RECIPE_B
        and replacement["cooking_date"] == "2026-12-09"
        and replacement["slot_revision"] == 2
        and replacement["week_version"] == 4,
        f"同一日期槽位引用 {replacement['old_recipe_name']}#{RECIPE_A} -> "
        f"{replacement['new_recipe_name']}#{RECIPE_B}；slot_revision=2，"
        f"W50 week_version=4（原子替换，旧引用已删除）",
    )

    # -- Verify from the weekly plan page ----------------------------------
    print("== 4. 从周计划页核对餐次引用与周配料数量 ==")
    page_after = store.plan_page(HOUSEHOLD_ID, W50)
    write_json("weekly_plan_page_w50_after.json", page_after)
    slot_by_date = {slot["cooking_date"]: slot for slot in page_after["slots"]}
    plan_qty = {item["name"]: item["description"] for item in page_after["plan_items"]}
    expected_plan_qty = {
        "洋葱": "4 个",    # B 2 + 周六 D 2
        "大米": "300 g",   # B 替换 A 的 200 g
        "鸡胸肉": "400 g",
        "蘑菇": "250 g",
        "奶油": "200 ml",
        "西兰花": "300 g",
        "大蒜": "2 个",
        "鸡蛋": "4 个",
    }
    check(
        "planner-page-reference-is-b",
        slot_by_date["2026-12-09"]["recipe_id"] == RECIPE_B
        and slot_by_date["2026-12-09"]["replaced_from_recipe_id"] == RECIPE_A
        and slot_by_date["2026-12-09"]["slot_revision"] == 2
        and all(slot["recipe_id"] != RECIPE_A for slot in page_after["slots"])
        and slot_by_date["2026-12-11"]["recipe_id"] == RECIPE_C
        and slot_by_date["2026-12-12"]["recipe_id"] == RECIPE_D,
        "周计划页 12-09 仅显示食谱 B（rev2，replaced_from=A）；"
        "W50 再无 A 引用；周五 C、周六 D 保持不变",
    )
    check(
        "planner-page-week-quantities",
        plan_qty == expected_plan_qty,
        "周计划页按周聚合配料数量: " + json.dumps(plan_qty, ensure_ascii=False, sort_keys=True),
    )

    # -- Verify server shopping list reconciliation ------------------------
    print("== 5. 服务端购物清单同步核对（含手工加购项） ==")
    view_after_server = store.shopping_list_view(HOUSEHOLD_ID, SHOPPINGLIST_ID, W50)
    write_json("shopping_list_w50_after_server.json", view_after_server)
    server_map = {item["name"]: item for item in view_after_server["items"]}
    expected_shopping = {
        "番茄": ("2 个", ["manual"]),
        "洋葱": ("4 个", ["plan"]),
        "大米": ("300 g", ["plan"]),
        "鸡胸肉": ("400 g", ["plan"]),
        "蘑菇": ("250 g", ["plan"]),
        "奶油": ("200 ml", ["plan"]),
        "西兰花": ("300 g", ["plan"]),
        "大蒜": ("2 个", ["plan"]),
        "鸡蛋": ("4 个", ["plan"]),
        "洗衣液": ("1 瓶", ["manual"]),
    }
    qty_ok = all(
        name in server_map
        and server_map[name]["description"] == desc
        and server_map[name]["sources"] == sources
        for name, (desc, sources) in expected_shopping.items()
    )
    check(
        "shopping-quantities-reconciled",
        qty_ok and "牛腩" not in server_map,
        "替换后清单: " + json.dumps(
            {n: server_map[n]["description"] for n in sorted(server_map)},
            ensure_ascii=False, sort_keys=True,
        ) + "；A 独有配料牛腩(500 g) 已移除",
    )
    check(
        "manual-addons-preserved",
        server_map["洗衣液"]["description"] == "1 瓶"
        and server_map["洗衣液"]["sources"] == ["manual"]
        and server_map["番茄"]["description"] == "2 个"
        and server_map["番茄"]["sources"] == ["manual"],
        "手工加购项 洗衣液 1 瓶 原样保留；与 A 重叠的手工 番茄 2 个 "
        "在 A 的 4 个撤销后仍保留（未被计划同步覆盖）",
    )

    # -- Second device re-read in the same week ----------------------------
    print("== 6. 第二台手机 phone-2 同周重新读取并核对数量 ==")
    pull_after = phone2.pull(store, HOUSEHOLD_ID, SHOPPINGLIST_ID, W50)
    device_after_lines = phone2.shopping_list(W50)
    device_after_map = line_map(device_after_lines)
    write_json(
        "second_device_shopping_list_w50_after.json",
        {
            "device": phone2.device_id,
            "week_key": W50,
            "pull": pull_after.to_dict(),
            "items": [line.to_dict() for line in device_after_lines],
        },
    )
    server_desc_map = {item["name"]: item["description"] for item in view_after_server["items"]}
    check(
        "device2-reread-matches-server",
        pull_after.accepted_version == 4
        and pull_after.superseded_slot_records == 4
        and device_after_map == server_desc_map,
        f"phone-2 重读合并到 v{pull_after.accepted_version}，"
        f"旧 A 槽位记录被取代 {pull_after.superseded_slot_records} 条；"
        f"第二设备清单与周计划页/服务端完全一致（{len(device_after_map)} 项）",
    )

    # Idempotent re-read.
    pull_again = phone2.pull(store, HOUSEHOLD_ID, SHOPPINGLIST_ID, W50)
    device_again_map = line_map(phone2.shopping_list(W50))
    check(
        "device2-reread-idempotent",
        pull_again.deduped_records > 0 and device_again_map == server_desc_map
        and device_again_map.get("洋葱") == "4 个",
        f"重复读取去重 {pull_again.deduped_records} 条，数量不翻倍（洋葱仍 4 个）",
    )

    # Stale older-version payload must not resurrect A.
    stale_v1_payload = {
        "week_key": W50,
        "week_version": 1,
        "slots": [
            {
                "cooking_date": "2026-12-09",
                "slot_revision": 1,
                "recipe_id": RECIPE_A,
                "recipe_name": "番茄牛腩饭",
                "ingredients": [
                    {"item_id": 201, "item_name": "牛腩", "description": "500 g",
                     "amount": "500", "unit": "g"},
                    {"item_id": 202, "item_name": "番茄", "description": "4 个",
                     "amount": "4", "unit": "个"},
                ],
            }
        ],
        "plan_items": [],
        "manual_items": [],
        "shopping_items": [],
    }
    stale_merge = wps.merge_same_week_records(
        phone2.merged_records, stale_v1_payload,
        current_week_key=W50, known_week_version=phone2.week_versions[W50],
    )
    check(
        "device2-rejects-older-week-version",
        stale_merge.ignored_stale_version is True
        and not any(r.item_name == "牛腩" for r in stale_merge.merged_records),
        "v1 旧周版本载荷被版本守卫拒绝，A 的牛腩/番茄数量不会复活",
    )

    # -- Overnight cross-week ----------------------------------------------
    print("== 7. 夜间跨周：2026-12-13 23:59 -> 2026-12-14 00:05（W50 -> W51） ==")
    cross_week_key = wps.week_key_for_instant(CROSS_AT)
    check(
        "cross-week-rollover",
        cross_week_key == W51 and wps.week_key_for_instant("2026-12-13T23:59:00+08:00") == W50,
        f"跨周时刻 {CROSS_AT.isoformat()} 解析为 {cross_week_key}",
    )
    # New week's Monday meal planned on phone-1 after midnight.
    store.create_slot(HOUSEHOLD_ID, NEXT_MONDAY, RECIPE_E, actor="phone-1/alice", at=CROSS_AT)
    w51_payload = store.device_payload(HOUSEHOLD_ID, SHOPPINGLIST_ID, W51)
    write_json("weekly_plan_page_w51.json", store.plan_page(HOUSEHOLD_ID, W51))
    w51_records = wps.records_from_payload(w51_payload)
    manual_lines = store.manual_items(HOUSEHOLD_ID, SHOPPINGLIST_ID)

    # Legacy buggy merge: union every cached week with no week scoping.
    legacy_records = wps.legacy_union_merge([stale_w50_a_records, w51_records])
    legacy_view_lines = wps.render_shopping_list_from_records(
        legacy_records, manual_lines, week_key=W51
    )
    legacy_map = line_map(legacy_view_lines)
    legacy_meals = sorted({
        f"{r.cooking_date}#{r.recipe_id}" for r in legacy_records
    })
    legacy_contaminated = (
        "牛腩" in legacy_map and legacy_map.get("牛腩") == "500 g"
        and "洋葱" in legacy_map and legacy_map.get("洋葱") == "3 个"
        and "大米" in legacy_map and legacy_map.get("大米") == "200 g"
        and "面条" in legacy_map and legacy_map.get("面条") == "300 g"
    )
    check(
        "legacy-merge-reproduces-cross-week-bug",
        legacy_contaminated
        and any(meal.startswith("2026-12-09#") and meal.endswith(f"#{RECIPE_A}") for meal in legacy_meals),
        "旧的无周界合并把上一周 W50 的 A 餐次与采购数量并入 W51 视图: "
        f"牛腩={legacy_map.get('牛腩')}, 洋葱={legacy_map.get('洋葱')}, "
        f"大米={legacy_map.get('大米')}; 混显餐次 {legacy_meals}",
    )

    # Fixed merge: only same week version records merge into W51.
    fixed_merge = wps.merge_same_week_records(
        stale_w50_a_records, w51_payload,
        current_week_key=W51, known_week_version=0,
    )
    fixed_view_lines = wps.render_shopping_list_from_records(
        fixed_merge.merged_records, manual_lines, week_key=W51
    )
    fixed_map = line_map(fixed_view_lines)
    stale_items = ["牛腩", "鸡胸肉", "蘑菇", "奶油", "西兰花", "鸡蛋", "洋葱", "大米", "大蒜", "番茄"]
    leaked = [name for name in stale_items if name in fixed_map and name != "番茄"]
    fixed_ok = (
        fixed_merge.accepted_week_key == W51
        and fixed_merge.accepted_version == 1
        and fixed_merge.ignored_other_week_records == len(stale_w50_a_records)
        and {r.week_key for r in fixed_merge.merged_records} == {W51}
        and fixed_map.get("面条") == "300 g"
        and fixed_map.get("青菜") == "200 g"
        and fixed_map.get("洗衣液") == "1 瓶"
        and fixed_map.get("番茄") == "2 个"  # manual layer only
        and not leaked
    )
    check(
        "fixed-merge-only-same-week-version",
        fixed_ok,
        f"周版本感知合并: 忽略 {fixed_merge.ignored_other_week_records} 条 W50 旧记录，"
        f"W51 清单={json.dumps(fixed_map, ensure_ascii=False, sort_keys=True)}；"
        f"泄漏的上周计划配料={leaked or '无'}",
    )
    write_json(
        "second_device_shopping_list_w51.json",
        {
            "device": "phone-2/bob",
            "current_week_key": W51,
            "fixed_merge": fixed_merge.to_dict(),
            "items": [line.to_dict() for line in fixed_view_lines],
        },
    )
    write_json(
        "week_merge_contrast.json",
        {
            "cross_at": CROSS_AT.isoformat(),
            "weeks": {"previous": W50, "current": W51},
            "legacy_union": {
                "meals_displayed": legacy_meals,
                "shopping_items": [line.to_dict() for line in legacy_view_lines],
                "contaminated": legacy_contaminated,
            },
            "versioned_same_week": {
                "merge": fixed_merge.to_dict(),
                "shopping_items": [line.to_dict() for line in fixed_view_lines],
                "clean": fixed_ok,
            },
        },
    )

    # Explicit history re-read of W50 from the second device after rollover.
    phone2_history = wps.DeviceClient("phone-2/bob-history")
    history_pull = phone2_history.pull(
        store, HOUSEHOLD_ID, SHOPPINGLIST_ID, W50, current_week_key=W51
    )
    history_slots = phone2_history.snapshots[W50]["slots"]
    wed_slot = next(s for s in history_slots if s["cooking_date"] == "2026-12-09")
    check(
        "device2-history-reread-w50-is-b",
        history_pull.accepted_week_key is None  # history read does not touch W51 view
        and wed_slot["recipe_id"] == RECIPE_B
        and wed_slot["slot_revision"] == 2,
        "跨周后第二设备显式重读 W50 历史，返回的是替换后的 B(rev2) 而非旧 A",
    )
    write_json("second_device_w50_history_reread.json", phone2_history.snapshots[W50])

    # -- Audit + final evidence --------------------------------------------
    audit = store.audit_events(HOUSEHOLD_ID)
    write_json("replacement_audit.json", audit)
    write_json(
        "device_sync_log.json",
        {
            "phone2_main": phone2.merge_diagnostics,
            "phone2_history": history_pull.to_dict(),
        },
    )

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    total = len(CHECKS)
    status = "passed" if passed == total else "failed"
    result = {
        "flow": "周计划餐次替换与购物数量同步",
        "flow_id": "weekly-plan-meal-replacement-sync",
        "run_at": datetime.now(SH_TZ).isoformat(timespec="seconds"),
        "status": status,
        "household_id": HOUSEHOLD_ID,
        "timezone": TIMEZONE,
        "anchors": {
            "replace_date": REPLACE_DATE.isoformat(),
            "replace_at": REPLACE_AT.isoformat(),
            "cross_week_at": CROSS_AT.isoformat(),
            "week_before": W50,
            "week_after": W51,
        },
        "replacement": {
            "date": "2026-12-09",
            "old_recipe": {"id": RECIPE_A, "name": "番茄牛腩饭"},
            "new_recipe": {"id": RECIPE_B, "name": "奶油蘑菇鸡"},
            "slot_revision": replacement["slot_revision"],
            "week_version": replacement["week_version"],
        },
        "verified_quantities": {
            "weekly_plan_page_w50_after": plan_qty,
            "second_device_w50_after": device_after_map,
            "second_device_w51_fixed": fixed_map,
            "manual_preserved": ["洗衣液=1 瓶", "番茄=2 个(manual)"],
            "removed_stale": ["牛腩=500 g (recipe A only)"],
        },
        "checks": [
            {"name": name, "ok": ok, "detail": detail} for name, ok, detail in CHECKS
        ],
        "evidence_dir": str(OUTPUT_DIR.relative_to(ROOT)),
    }
    write_json("flow_result.json", result)
    _write_summary(result)

    conn.commit()
    conn.close()

    print()
    if status == "passed":
        print(f"FLOW_OK: {passed} checks passed")
        print(f"Evidence: {OUTPUT_DIR}")
        return 0
    print(f"FLOW_FAILED: {passed}/{total} checks passed")
    return 1


def _write_summary(result: dict[str, Any]) -> None:
    r = result
    lines: list[str] = []
    lines.append("# 周计划餐次替换与购物数量同步 — 流程核对报告")
    lines.append("")
    lines.append(f"- 运行时间：{r['run_at']}（Asia/Shanghai）")
    lines.append(f"- 家庭：暖居家庭（id={r['household_id']}）；购物清单 id={SHOPPINGLIST_ID}")
    lines.append(f"- 流程状态：**{r['status']}**（{sum(1 for c in r['checks'] if c['ok'])}/{len(r['checks'])} 项断言通过）")
    lines.append("")
    lines.append("## 场景锚点")
    lines.append("")
    lines.append(f"- 替换餐次日期：{r['anchors']['replace_date']}（周三，{W50}），替换时刻 {r['anchors']['replace_at']}")
    lines.append(f"- 替换内容：食谱 A「番茄牛腩饭」(id={RECIPE_A}) → 食谱 B「奶油蘑菇鸡」(id={RECIPE_B})，同一日期槽位引用被替换，slot_revision=2，W50 week_version=4")
    lines.append(f"- 夜间跨周：{r['anchors']['cross_week_at']}（周日 23:59 后 → 周一 00:05），周版本 {W50} → {W51}")
    lines.append("")
    lines.append("## 1. 周计划页核对（替换后 W50 周聚合配料）")
    lines.append("")
    lines.append("| 配料 | 周计划页数量 | 构成 |")
    lines.append("| --- | --- | --- |")
    composition = {
        "洋葱": "B 2 个 + 周六 D「洋葱炒蛋」2 个 = 4 个",
        "大米": "B 300 g（替换 A 的 200 g）",
        "鸡胸肉": "B 400 g",
        "蘑菇": "B 250 g",
        "奶油": "B 200 ml",
        "西兰花": "周五 C 300 g",
        "大蒜": "周五 C 2 个",
        "鸡蛋": "周六 D 4 个",
    }
    for name, qty in r["verified_quantities"]["weekly_plan_page_w50_after"].items():
        lines.append(f"| {name} | {qty} | {composition.get(name, '')} |")
    lines.append("")
    lines.append("> 周计划页 2026-12-09 槽位仅引用食谱 B（replaced_from=A，rev2）；W50 全周不再存在食谱 A 的计划引用。")
    lines.append("")
    lines.append("## 2. 第二台手机购物清单核对（同周重新读取 W50 后）")
    lines.append("")
    lines.append("| 配料 | 第二设备清单数量 | 来源 |")
    lines.append("| --- | --- | --- |")
    sources_w50 = {
        "番茄": "手工加购 2 个（A 的 4 个已撤销）",
        "洋葱": "计划 B+D 4 个",
        "大米": "计划 B 300 g",
        "鸡胸肉": "计划 B 400 g",
        "蘑菇": "计划 B 250 g",
        "奶油": "计划 B 200 ml",
        "西兰花": "计划 C 300 g",
        "大蒜": "计划 C 2 个",
        "鸡蛋": "计划 D 4 个",
        "洗衣液": "用户手工加购 1 瓶（全程保留）",
    }
    for name, qty in r["verified_quantities"]["second_device_w50_after"].items():
        lines.append(f"| {name} | {qty} | {sources_w50.get(name, '')} |")
    lines.append("")
    lines.append(f"- 旧配料清除：**牛腩 500 g（食谱 A 独有）不再出现在周计划页与第二设备清单**。")
    lines.append(f"- 手工加购保留：**洗衣液 1 瓶**、与 A 重叠的**番茄 2 个（手工层）**在替换与跨周后均保留。")
    lines.append("- 第二设备重复读取同一周版本不翻倍；更旧的 v1 载荷被版本守卫拒绝。")
    lines.append("")
    lines.append("## 3. 夜间跨周与第二设备合并规则")
    lines.append("")
    lines.append("- 旧的无周界合并（复现缺陷）：把手机中残留的 W50/A 缓存记录与 W51 新周记录直接并集，")
    lines.append("  W51 视图错误出现 `牛腩 500 g`、`洋葱 3 个`、`大米 200 g` 以及上一周 12-09#A 等餐次。")
    lines.append("- 修复后的同周版本合并：当前周=W51 时，W50 的 8 条旧记录全部排除（仅留作历史），")
    lines.append("  W51 购物清单只含新周计划 `面条 300 g`、`青菜 200 g`，加跨周保留的手工项 `番茄 2 个`、`洗衣液 1 瓶`。")
    lines.append("- 跨周后第二设备显式重读 W50 历史，得到的是替换后的 B(rev2)，而非旧 A。")
    lines.append("")
    lines.append("## 4. 断言明细")
    lines.append("")
    for check in r["checks"]:
        mark = "✅" if check["ok"] else "❌"
        lines.append(f"- {mark} `{check['name']}`：{check['detail']}")
    lines.append("")
    lines.append("## 证据文件")
    lines.append("")
    for name in [
        "flow_result.json", "flow_summary.md",
        "weekly_plan_page_w50_before.json", "weekly_plan_page_w50_after.json",
        "shopping_list_w50_before_server.json", "shopping_list_w50_after_server.json",
        "second_device_shopping_list_w50_after.json",
        "second_device_shopping_list_w51.json",
        "second_device_w50_history_reread.json",
        "week_merge_contrast.json", "replacement_result.json",
        "replacement_audit.json", "device_sync_log.json",
        "weekly_plan_replacement_flow.sqlite3",
    ]:
        lines.append(f"- `{r['evidence_dir']}/{name}`")
    lines.append("")
    OUTPUT_DIR.joinpath("flow_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
