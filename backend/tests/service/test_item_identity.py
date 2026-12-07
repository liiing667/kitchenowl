"""Tests for framework-independent item merge/alias identity rules."""

from datetime import datetime, timezone

import pytest

from app.service.item_identity import (
    ItemIdentityCycleError,
    aggregate_purchase_trend,
    classify_product_name,
    ensure_merge_allowed,
    normalize_product_name,
    resolve_identity,
    same_product_name,
)


def test_normalize_collapses_only_whitespace_variants():
    assert normalize_product_name("燕麦 牛奶") == "燕麦牛奶"
    assert normalize_product_name(" 燕麦牛奶\t ") == "燕麦牛奶"
    assert normalize_product_name("燕麦\u3000牛奶") == "燕麦牛奶"
    assert same_product_name("Oat  Milk", "oat milk")
    assert not same_product_name("燕麦牛奶", "燕麦酸奶")


def test_first_merge_creates_acyclic_source_to_canonical_edge():
    edges = [(102, 101)]  # spaced variant 102 merged into normal item 101

    assert resolve_identity(edges, 102) == (101, [102, 101])
    assert resolve_identity(edges, 101) == (101, [101])
    # Validation happens before the new edge is inserted.
    ensure_merge_allowed([], source_item_id=102, target_item_id=101)


def test_reverse_merge_is_rejected_as_cycle_without_mutating_graph():
    edges = [(102, 101)]

    with pytest.raises(ItemIdentityCycleError) as exc_info:
        # Request "merge canonical 101 into retired variant 102":
        # new edge 101 -> 102 would close 101 -> 102 -> 101.
        ensure_merge_allowed(edges, source_item_id=101, target_item_id=102)

    assert exc_info.value.cycle == (102, 101, 102)
    assert edges == [(102, 101)]


def test_chain_merges_resolve_to_current_canonical():
    # A(1) -> B(2), then B(2) -> C(3).
    first_edges = [(1, 2)]
    ensure_merge_allowed(first_edges, source_item_id=2, target_item_id=3)
    chained_edges = [(1, 2), (2, 3)]
    assert resolve_identity(chained_edges, 1) == (3, [1, 2, 3])
    assert resolve_identity(chained_edges, 2) == (3, [2, 3])


def test_self_merge_and_duplicate_edge_are_rejected():
    with pytest.raises(ValueError):
        ensure_merge_allowed([], 7, 7)
    with pytest.raises(ValueError):
        ensure_merge_allowed([(1, 2)], 1, 2)


def test_classification_uses_active_name_then_historical_alias():
    active_items = [
        {"id": 101, "name": "燕麦牛奶", "category_id": 201},
        {"id": 103, "name": "全麦面包", "category_id": 202},
    ]
    aliases = [
        {
            "source_item_id": 102,
            "source_name": "燕麦 牛奶",
            "target_item_id": 101,
            "target_name": "燕麦牛奶",
        }
    ]
    edges = [(102, 101)]

    direct = classify_product_name(
        "燕麦牛奶", active_items=active_items, aliases=aliases
    )
    assert direct["item_id"] == 101
    assert direct["match_type"] == "active_name"

    via_alias = classify_product_name(
        "燕麦 牛奶", active_items=active_items, aliases=aliases
    )
    assert via_alias is not None
    assert via_alias["item_id"] == 101
    assert via_alias["match_type"] in {"active_name", "historical_alias"}

    # A historical spelling that is no longer the active catalog spelling uses
    # the alias graph rather than creating a new identity.
    renamed_aliases = [
        {
            "source_item_id": 102,
            "source_name": "旧包装 燕麦奶",
            "target_item_id": 101,
            "target_name": "燕麦牛奶",
        }
    ]
    renamed = classify_product_name(
        "旧包装 燕麦奶", active_items=active_items, aliases=renamed_aliases
    )
    assert renamed is not None
    assert renamed["item_id"] == 101
    assert renamed["match_type"] == "historical_alias"

    # The classifier is cycle-safe after a rejected reverse attempt: the
    # stored graph still contains only the original acyclic edge.
    with pytest.raises(ItemIdentityCycleError):
        ensure_merge_allowed(edges, 101, 102)
    again = classify_product_name(
        "燕麦 牛奶", active_items=active_items, aliases=aliases
    )
    assert again is not None
    assert again["item_id"] == 101

    assert classify_product_name("", active_items=active_items) is None
    assert (
        classify_product_name("不存在商品", active_items=active_items, aliases=aliases)
        is None
    )


def test_purchase_trend_moves_old_variant_history_to_canonical():
    records = [
        {
            "item_id": 102,
            "created_at": datetime(2026, 10, 12, tzinfo=timezone.utc).isoformat(),
            "amount": 12.8,
        },
        {
            "item_id": 102,
            "created_at": datetime(2026, 11, 8, tzinfo=timezone.utc).isoformat(),
            "amount": 15.0,
        },
        {
            "item_id": 102,
            "created_at": datetime(2026, 11, 29, tzinfo=timezone.utc).isoformat(),
            "amount": 14.5,
        },
        {
            "item_id": 101,
            "created_at": datetime(2026, 11, 20, tzinfo=timezone.utc).isoformat(),
            "amount": 16.0,
        },
        {
            "item_id": 101,
            "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat(),
            "amount": 13.9,
        },
        {
            "item_id": 103,
            "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc).isoformat(),
            "amount": 8.0,
        },
    ]

    before = aggregate_purchase_trend(records)
    assert before["total_purchase_count"] == 6
    assert {bucket["period"] for bucket in before["buckets"]} == {
        "2026-10",
        "2026-11",
        "2026-12",
    }
    november = next(b for b in before["buckets"] if b["period"] == "2026-11")
    assert {item["item_id"] for item in november["items"]} == {101, 102}

    after = aggregate_purchase_trend(records, edges=[(102, 101)])
    assert after["total_purchase_count"] == 6
    assert after["total_amount"] == pytest.approx(80.2)
    november = next(b for b in after["buckets"] if b["period"] == "2026-11")
    assert november["purchase_count"] == 3
    assert november["total_amount"] == pytest.approx(45.5)
    # All November milk variants resolve to canonical item 101.
    assert [item["item_id"] for item in november["items"]] == [101]
    december = next(b for b in after["buckets"] if b["period"] == "2026-12")
    assert {item["item_id"] for item in december["items"]} == {101, 103}


def test_one_source_cannot_have_two_different_canonical_edges():
    edges = [(102, 101)]
    with pytest.raises(ValueError):
        ensure_merge_allowed(edges, source_item_id=102, target_item_id=103)


def test_rejected_cycle_does_not_alter_edge_list():
    edges = [(102, 101)]
    before = list(edges)
    with pytest.raises(ItemIdentityCycleError):
        ensure_merge_allowed(edges, 101, 102)
    assert edges == before == [(102, 101)]
