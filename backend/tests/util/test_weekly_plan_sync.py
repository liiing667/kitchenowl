"""Tests for the weekly plan meal-replacement / shopping sync rules.

These tests exercise the framework-independent engine in
``app.util.weekly_plan_sync`` and cover the exact acceptance scenario of the
“周计划餐次替换与购物数量同步” workflow:

* replacing recipe A with B on the same date swaps the plan reference and
  bumps the slot/week version;
* quantities contributed by the old recipe are revoked while the new
  recipe's quantities and every other week slot remain;
* user manually added shopping items (including an item that overlaps a
  planned ingredient) are preserved;
* a second device re-read merges only same-week records / same version
  lineage and never merges a previous week's stale quantities.
"""

from datetime import date, datetime, timezone, timedelta

import pytest

from app.util.weekly_plan_sync import (
    DEFAULT_TIMEZONE,
    DeviceClient,
    IngredientSeed,
    RecipeSeed,
    WeeklyPlanSyncStore,
    iso_week_key,
    merge_descriptions,
    merge_same_week_records,
    records_from_payload,
    week_key_for_instant,
)


SH_TZ = timezone(timedelta(hours=8))
W50 = "2026-W50"
W51 = "2026-W51"
WED = date(2026, 12, 9)
MON_NEXT = date(2026, 12, 14)


def _recipes():
    return [
        RecipeSeed(
            101,
            "番茄牛腩饭",
            (
                IngredientSeed(201, "牛腩", "500 g"),
                IngredientSeed(202, "番茄", "4 个"),
                IngredientSeed(203, "洋葱", "1 个"),
                IngredientSeed(204, "大米", "200 g"),
            ),
        ),
        RecipeSeed(
            102,
            "奶油蘑菇鸡",
            (
                IngredientSeed(205, "鸡胸肉", "400 g"),
                IngredientSeed(206, "蘑菇", "250 g"),
                IngredientSeed(207, "奶油", "200 ml"),
                IngredientSeed(203, "洋葱", "2 个"),
                IngredientSeed(204, "大米", "300 g"),
            ),
        ),
        RecipeSeed(
            103,
            "清炒时蔬",
            (
                IngredientSeed(208, "西兰花", "300 g"),
                IngredientSeed(209, "大蒜", "2 个"),
            ),
        ),
        RecipeSeed(
            104,
            "洋葱炒蛋",
            (
                IngredientSeed(203, "洋葱", "2 个"),
                IngredientSeed(210, "鸡蛋", "4 个"),
            ),
        ),
        RecipeSeed(
            105,
            "周一汤面",
            (
                IngredientSeed(211, "面条", "300 g"),
                IngredientSeed(212, "青菜", "200 g"),
            ),
        ),
    ]


@pytest.fixture
def store():
    import sqlite3

    conn = sqlite3.connect(":memory:")
    db = WeeklyPlanSyncStore(conn)
    db.init_household(69053, timezone=DEFAULT_TIMEZONE, shoppinglist_id=9053)
    for recipe in _recipes():
        db.seed_recipe(69053, recipe)
    yield db
    conn.close()


def _seed_w50(db: WeeklyPlanSyncStore) -> None:
    db.create_slot(69053, WED, 101, at=datetime(2026, 12, 9, 12, tzinfo=SH_TZ))
    db.create_slot(69053, date(2026, 12, 11), 103)
    db.create_slot(69053, date(2026, 12, 12), 104)
    db.add_manual_item(69053, 9053, 301, "洗衣液", "1 瓶", created_by="phone-1")
    # User manually added tomatoes that overlap recipe A's tomatoes.
    db.add_manual_item(69053, 9053, 202, "番茄", "2 个", created_by="phone-1")


def test_week_keys_follow_iso_and_overnight_cross_week():
    assert iso_week_key(date(2026, 12, 7)) == W50
    assert iso_week_key(WED) == W50
    assert iso_week_key(date(2026, 12, 13)) == W50
    assert iso_week_key(MON_NEXT) == W51
    assert week_key_for_instant("2026-12-13T23:59:00+08:00") == W50
    assert week_key_for_instant("2026-12-14T00:05:00+08:00") == W51
    # The same instant is still the previous week in Los Angeles.
    assert (
        week_key_for_instant("2026-12-14T00:05:00+08:00", "America/Los_Angeles")
        == W50
    )


@pytest.mark.parametrize(
    "left,right,expected",
    [
        ("500 g", "1 kg", "1500 g"),
        ("200 g", "300 g", "500 g"),
        ("200 ml", "200 ml", "400 ml"),
        ("4 个", "2 个", "6 个"),
        ("2 个", "1 个", "3 个"),
        ("1 瓶", "1 瓶", "2 瓶"),
    ],
)
def test_quantity_merge_sums_compatible_units(left, right, expected):
    assert merge_descriptions(left, right) == expected


def test_before_replacement_shows_recipe_a_quantities_with_manual(store):
    _seed_w50(store)
    view = {item["name"]: item for item in store.shopping_list_view(69053, 9053, W50)["items"]}
    assert view["牛腩"]["description"] == "500 g"
    # 4 个 from recipe A + 2 个 manually added.
    assert view["番茄"]["description"] == "6 个"
    assert view["番茄"]["sources"] == ["plan", "manual"]
    # A's onion (1) + the Saturday slot (2).
    assert view["洋葱"]["description"] == "3 个"
    assert view["大米"]["description"] == "200 g"
    assert view["洗衣液"]["description"] == "1 瓶"
    assert view["洗衣液"]["sources"] == ["manual"]


def test_replace_swaps_reference_and_reconciles_quantities(store):
    _seed_w50(store)
    result = store.replace_slot(
        69053, WED, 102, actor="phone-1",
        at=datetime(2026, 12, 9, 18, 30, tzinfo=SH_TZ),
    )

    # The date slot now references B, revision and week version advanced.
    assert result["old_recipe_id"] == 101
    assert result["new_recipe_id"] == 102
    assert result["slot_revision"] == 2
    assert result["week_version"] == 4

    page = store.plan_page(69053, W50)
    slot_by_date = {slot["cooking_date"]: slot for slot in page["slots"]}
    assert slot_by_date["2026-12-09"]["recipe_id"] == 102
    assert slot_by_date["2026-12-09"]["replaced_from_recipe_id"] == 101
    assert slot_by_date["2026-12-09"]["slot_revision"] == 2
    # No W50 slot references recipe A anymore.
    assert all(slot["recipe_id"] != 101 for slot in page["slots"])
    # The other two week slots are untouched.
    assert slot_by_date["2026-12-11"]["recipe_id"] == 103
    assert slot_by_date["2026-12-12"]["recipe_id"] == 104

    plan = {item["name"]: item["description"] for item in page["plan_items"]}
    assert plan == {
        "洋葱": "4 个",   # B 2 + D 2
        "大米": "300 g",  # B replaces A's 200 g
        "鸡胸肉": "400 g",
        "蘑菇": "250 g",
        "奶油": "200 ml",
        "西兰花": "300 g",
        "大蒜": "2 个",
        "鸡蛋": "4 个",
    }

    view = {item["name"]: item for item in store.shopping_list_view(69053, 9053, W50)["items"]}
    # A-only ingredient is fully revoked.
    assert "牛腩" not in view
    # A's tomato quantity is gone but the manual 2 个 remains.
    assert view["番茄"]["description"] == "2 个"
    assert view["番茄"]["sources"] == ["manual"]
    # B quantities and the untouched Saturday slot are present.
    assert view["洋葱"]["description"] == "4 个"
    assert view["大米"]["description"] == "300 g"
    assert view["鸡胸肉"]["description"] == "400 g"
    assert view["蘑菇"]["description"] == "250 g"
    assert view["奶油"]["description"] == "200 ml"
    assert view["鸡蛋"]["description"] == "4 个"
    # User manual add-on survives the replacement.
    assert view["洗衣液"]["description"] == "1 瓶"

    # Audit trail keeps both revisions.
    actions = [event["action"] for event in store.audit_events(69053)]
    assert "meal_replaced" in actions
    replacement = next(e for e in store.audit_events(69053) if e["action"] == "meal_replaced")
    assert replacement["before_json"]["recipe_id"] == 101
    assert replacement["after_json"]["recipe_id"] == 102


def test_second_device_same_week_reread_gets_replacement_and_is_idempotent(store):
    _seed_w50(store)
    phone2 = DeviceClient("phone-2")
    phone2.set_current_week(W50)
    first = phone2.pull(store, 69053, 9053, W50)
    assert first.accepted_version == 3
    stale_a_records = list(phone2.merged_records)
    assert any(r.item_name == "牛腩" for r in stale_a_records)

    store.replace_slot(
        69053, WED, 102, actor="phone-1",
        at=datetime(2026, 12, 9, 18, 30, tzinfo=SH_TZ),
    )
    second = phone2.pull(store, 69053, 9053, W50)
    assert second.accepted_version == 4
    assert second.superseded_slot_records == 4  # A's four ingredients
    device_view = {line.name: line.description for line in phone2.shopping_list(W50)}
    assert "牛腩" not in device_view
    assert device_view["番茄"] == "2 个"
    assert device_view["洋葱"] == "4 个"
    assert device_view["鸡胸肉"] == "400 g"
    assert device_view["洗衣液"] == "1 瓶"

    # Re-reading the same authoritative snapshot does not double quantities.
    before_count = len(phone2.shopping_list(W50))
    third = phone2.pull(store, 69053, 9053, W50)
    assert third.deduped_records > 0
    assert len(phone2.shopping_list(W50)) == before_count
    assert {line.name: line.description for line in phone2.shopping_list(W50)}["洋葱"] == "4 个"


def test_older_week_version_payload_is_rejected(store):
    _seed_w50(store)
    phone2 = DeviceClient("phone-2")
    phone2.pull(store, 69053, 9053, W50)
    store.replace_slot(69053, WED, 102)
    phone2.pull(store, 69053, 9053, W50)
    known_version = phone2.week_versions[W50]

    stale_payload = {
        "week_key": W50,
        "week_version": 1,
        "slots": [
            {
                "cooking_date": "2026-12-09",
                "slot_revision": 1,
                "recipe_id": 101,
                "recipe_name": "番茄牛腩饭",
                "ingredients": [
                    {"item_id": 201, "item_name": "牛腩", "description": "500 g",
                     "amount": "500", "unit": "g"}
                ],
            }
        ],
    }
    result = merge_same_week_records(
        phone2.merged_records, stale_payload,
        current_week_key=W50, known_week_version=known_version,
    )
    assert result.ignored_stale_version is True
    assert not any(r.item_name == "牛腩" for r in result.merged_records)


def test_cross_week_reread_merges_only_same_week_version(store):
    _seed_w50(store)
    phone2 = DeviceClient("phone-2")
    phone2.set_current_week(W50)
    phone2.pull(store, 69053, 9053, W50)
    stale_w50_a = list(phone2.merged_records)

    # Overnight cross-week: a new W51 Monday slot is planned.
    store.create_slot(
        69053, MON_NEXT, 105,
        at=datetime(2026, 12, 14, 0, 5, tzinfo=SH_TZ),
    )
    w51_payload = store.device_payload(69053, 9053, W51)
    w51_records = records_from_payload(w51_payload)

    # The fixed merger excludes every W50 record from the W51 merge.
    fixed = merge_same_week_records(
        stale_w50_a, w51_payload, current_week_key=W51, known_week_version=0
    )
    assert fixed.accepted_week_key == W51
    assert fixed.accepted_version == 1
    assert fixed.ignored_other_week_records == 8
    assert {r.week_key for r in fixed.merged_records} == {W51}

    view = {
        line.name: line.description
        for line in __import__("app.util.weekly_plan_sync", fromlist=["render_shopping_list_from_records"])
        .render_shopping_list_from_records(fixed.merged_records, phone2.manual_items, week_key=W51)
    }
    # New week quantities are visible ...
    assert view["面条"] == "300 g"
    assert view["青菜"] == "200 g"
    # ... previous-week plan quantities are not merged in ...
    for stale_item in ("牛腩", "鸡胸肉", "蘑菇", "奶油", "西兰花", "鸡蛋", "洋葱", "大米", "大蒜"):
        assert stale_item not in view, f"previous-week item {stale_item} leaked into W51"
    # ... but week-independent manual add-ons persist.
    assert view["洗衣液"] == "1 瓶"
    assert view["番茄"] == "2 个"

    # An explicit history re-read of W50 returns the post-replacement state
    # (this test replaces the slot first for the history assertion).
    store.replace_slot(69053, WED, 102)
    history_client = DeviceClient("phone-2-history")
    history_client.pull(store, 69053, 9053, W50, current_week_key=W51)
    history_slots = history_client.snapshots[W50]["slots"]
    assert next(s for s in history_slots if s["cooking_date"] == "2026-12-09")["recipe_id"] == 102


def test_legacy_union_merge_reproduces_cross_week_contamination(store):
    """Contrast test: the old union merge would show last week's quantities."""
    _seed_w50(store)
    phone2 = DeviceClient("phone-2")
    phone2.pull(store, 69053, 9053, W50)
    stale_w50_a = list(phone2.merged_records)
    store.create_slot(69053, MON_NEXT, 105)
    w51_records = records_from_payload(store.device_payload(69053, 9053, W51))

    from app.util.weekly_plan_sync import legacy_union_merge, records_to_shopping_lines

    contaminated = records_to_shopping_lines(legacy_union_merge([stale_w50_a, w51_records]))
    names = {line.name for line in contaminated}
    assert "牛腩" in names  # previous-week A quantity still attached
    assert "面条" in names   # current-week item also present
