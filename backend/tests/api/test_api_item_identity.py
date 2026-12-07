from datetime import datetime, timezone

from app.models import Association, History, Item, ItemAlias, Shoppinglist, Status


def create_item(client, household_id: int, name: str) -> dict:
    response = client.post(
        f"/api/household/{household_id}/item",
        json={"name": name},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_legacy_merge_endpoint_moves_history_and_rejects_reverse_cycle(
    user_client_with_household, household_id, shoppinglist_id
):
    client = user_client_with_household
    canonical = create_item(client, household_id, "燕麦牛奶")
    spaced = create_item(client, household_id, "燕麦 牛奶")
    bread = create_item(client, household_id, "全麦面包")
    egg = create_item(client, household_id, "鸡蛋")

    shoppinglist = Shoppinglist.find_by_id(shoppinglist_id)
    assert shoppinglist is not None
    for index, created_at in enumerate(
        [
            datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc),
        ]
    ):
        History(
            shoppinglist_id=shoppinglist.id,
            item_id=spaced["id"],
            status=Status.DROPPED,
            description="1L",
            created_at=created_at,
        ).save()

    Association.create(
        antecedent_id=spaced["id"],
        consequent_id=bread["id"],
        support=0.25,
        confidence=0.6,
        lift=1.8,
    )

    response = client.post(
        f"/api/item/{canonical['id']}",
        json={"merge_item_id": spaced["id"]},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["id"] == canonical["id"]

    assert Item.find_by_id(spaced["id"]) is None
    assert Item.find_by_id(canonical["id"]) is not None
    assert Item.find_by_id(bread["id"]).id == bread["id"]
    assert Item.find_by_id(egg["id"]).id == egg["id"]

    alias = ItemAlias.query.filter_by(source_item_id=spaced["id"]).one()
    assert alias.household_id == household_id
    assert alias.target_item_id == canonical["id"]
    assert alias.source_name == "燕麦 牛奶"
    assert alias.target_name == "燕麦牛奶"
    assert alias.normalized_source_name == "燕麦牛奶"
    assert alias.reason == "manual_merge"

    assert History.query.filter_by(item_id=spaced["id"]).count() == 0
    assert History.query.filter_by(item_id=canonical["id"]).count() == 3
    assert Association.query.filter_by(antecedent_id=spaced["id"]).count() == 0
    assert (
        Association.query.filter_by(
            antecedent_id=canonical["id"], consequent_id=bread["id"]
        ).count()
        == 1
    )

    items_response = client.get(f"/api/household/{household_id}/item")
    assert items_response.status_code == 200
    settings_ids = [item["id"] for item in items_response.get_json()]
    assert canonical["id"] in settings_ids
    assert spaced["id"] not in settings_ids
    assert bread["id"] in settings_ids
    assert egg["id"] in settings_ids

    aliases_response = client.get(f"/api/household/{household_id}/item/aliases")
    assert aliases_response.status_code == 200
    assert len(aliases_response.get_json()) == 1

    reverse_response = client.post(
        f"/api/household/{household_id}/item/merge",
        json={
            "source_item_id": canonical["id"],
            "target_item_id": spaced["id"],
        },
    )
    assert reverse_response.status_code == 409
    reverse_data = reverse_response.get_json()
    assert reverse_data["error"] == "alias_cycle"
    assert reverse_data["cycle"] == [
        spaced["id"],
        canonical["id"],
        spaced["id"],
    ]
    assert "alias cycle" in reverse_data["msg"]

    # The rejected reverse request must not create another edge or move data.
    assert ItemAlias.query.count() == 1
    assert History.query.filter_by(item_id=canonical["id"]).count() == 3

    classify_response = client.get(
        f"/api/household/{household_id}/item/classify",
        query_string={"name": "燕麦 牛奶"},
    )
    assert classify_response.status_code == 200
    classification = classify_response.get_json()
    assert classification["canonical_item_id"] == canonical["id"]
    assert classification["canonical_name"] == "燕麦牛奶"
    assert classification["match_type"] == "active_name"

    trend_response = client.get(
        f"/api/household/{household_id}/item/purchase-trend?bucket=month"
    )
    assert trend_response.status_code == 200
    trend = trend_response.get_json()
    assert trend["total_purchase_count"] == 3
    november = next(
        bucket for bucket in trend["buckets"] if bucket["period"] == "2026-11"
    )
    assert november["purchase_count"] == 2
    assert [item["item_id"] for item in november["items"]] == [canonical["id"]]


def test_dedicated_merge_endpoint_validates_self_merge(
    user_client_with_household, household_id
):
    client = user_client_with_household
    item = create_item(client, household_id, "独立商品")

    self_response = client.post(
        f"/api/household/{household_id}/item/merge",
        json={"source_item_id": item["id"], "target_item_id": item["id"]},
    )
    assert self_response.status_code == 400
    assert ItemAlias.query.count() == 0

    canonical = create_item(client, household_id, "脱脂牛奶")
    spaced = create_item(client, household_id, "脱脂 牛奶")
    merge_response = client.post(
        f"/api/household/{household_id}/item/merge",
        json={
            "source_item_id": spaced["id"],
            "target_item_id": canonical["id"],
            "merge_batch_id": "api-test-batch",
        },
    )
    assert merge_response.status_code == 200, merge_response.get_data(as_text=True)
    payload = merge_response.get_json()
    assert payload["target"]["id"] == canonical["id"]
    assert payload["alias"]["source_item_id"] == spaced["id"]
    assert payload["alias"]["merge_batch_id"] == "api-test-batch"
    assert payload["merge_counts"]["moved_history"] == 0

    reverse_response = client.post(
        f"/api/household/{household_id}/item/merge",
        json={"source_item_id": canonical["id"], "target_item_id": spaced["id"]},
    )
    assert reverse_response.status_code == 409
    assert ItemAlias.query.count() == 1
