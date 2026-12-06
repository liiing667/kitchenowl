import json

from app.controller.recipe import recipe_controller

SCRAPE_URL = "https://recipe.example/breakfast-timeout?utm_source=first#step"
RETRY_URL = "https://recipe.example/breakfast-timeout?utm_campaign=retry"


def _partial_edited_draft():
    return {
        "recipe": {
            "name": "同名早餐",
            "description": "1. 用户确认的第一步：打散鸡蛋\n2. 用户补充：小火慢煎",
            "source": SCRAPE_URL,
            "time": 12,
        },
        "items": {
            "鸡蛋 2个": {"name": "鸡蛋", "description": "2个", "optional": False},
            "面粉 100g": {"name": "面粉", "description": "100 g", "optional": False},
        },
        "edited_fields": ["description", "name"],
        "edited_item_keys": ["鸡蛋 2个"],
    }


def _successful_scrape_payload():
    return {
        "recipe": {
            "name": "同名早餐",
            "description": (
                "1. 网站步骤：打散鸡蛋\n2. 网站步骤：倒入平底锅\n3. 网站步骤：撒盐"
            ),
            "source": RETRY_URL,
            "time": 20,
        },
        "items": {
            "鸡蛋 2个": {"name": "鸡蛋", "description": "2个", "optional": False},
            "面粉 100g": {"name": "面粉", "description": "100 g", "optional": False},
            "盐 1g": {"name": "盐", "description": "1 g", "optional": True},
        },
    }


def test_scrape_draft_merge_identity_and_shopping_binding(
    user_client_with_household,
    household_id,
    shoppinglist_id,
    monkeypatch,
):
    client = user_client_with_household
    recipe_base = f"/api/household/{household_id}/recipe"
    draft_base = f"{recipe_base}/scrape-drafts"

    def failing_scrape(url, household):
        raise TimeoutError("simulated interrupted recipe fetch")

    monkeypatch.setattr(recipe_controller, "scrape", failing_scrape)

    # The first link interrupts before a usable final scrape.  The request is
    # still persisted with a stable draft/request identity.
    first_response = client.post(f"{recipe_base}/scrape", json={"url": SCRAPE_URL})
    assert first_response.status_code == 500
    first_error = first_response.get_json()
    assert first_error["draft_id"] > 0
    draft_id = first_error["draft_id"]
    first_request_id = first_error["scrape_request_id"]
    assert first_request_id

    # The user continues editing the steps and ingredient matches in the draft.
    patch_response = client.patch(
        f"{draft_base}/{draft_id}", json=_partial_edited_draft()
    )
    assert patch_response.status_code == 200, patch_response.get_data(as_text=True)
    patched_draft = patch_response.get_json()
    assert patched_draft["edited_fields"] == ["description", "name"]
    assert patched_draft["confirm_steps"] is False

    # The retry uses NDJSON like the Flutter client and carries the draft
    # identity; the server must merge instead of replacing the draft.
    successful_payload = _successful_scrape_payload()

    def successful_stream(url, household):
        yield {"status": "fetching_website"}
        yield {"status": "scraping_recipe"}
        return successful_payload

    monkeypatch.setattr(recipe_controller, "scrapeStream", successful_stream)

    retry_response = client.post(
        f"{recipe_base}/scrape",
        json={
            "url": RETRY_URL,
            "stream": True,
            "draft_id": draft_id,
            "request_id": "retry-request-1",
        },
        headers={"Accept": "application/x-ndjson"},
    )
    assert retry_response.status_code == 200, retry_response.get_data(as_text=True)
    events = [
        json.loads(line)
        for line in retry_response.data.decode().splitlines()
        if line.strip()
    ]
    done_events = [event for event in events if event.get("status") == "done"]
    assert len(done_events) == 1
    retry_data = done_events[0]["data"]

    assert retry_data["draft_id"] == draft_id
    assert retry_data["scrape_request_id"] == "retry-request-1"
    assert retry_data["attempt_count"] == 2
    description = retry_data["recipe"]["description"]
    assert "用户确认的第一步：打散鸡蛋" in description
    assert "用户补充：小火慢煎" in description
    assert "倒入平底锅" in description
    assert "description" in retry_data["merge"]["recipe"]["preserved_fields"]
    assert "盐 1g" in retry_data["items"]

    # Request history links the retry to the original failed request.
    draft_detail = client.get(f"{draft_base}/{draft_id}").get_json()
    requests = draft_detail["scrape_requests"]
    assert [request["attempt_number"] for request in requests] == [1, 2]
    assert requests[0]["request_id"] == first_request_id
    assert requests[0]["status"] == "failed"
    assert requests[1]["request_id"] == "retry-request-1"
    assert requests[1]["parent_request_id"] == first_request_id
    assert requests[1]["status"] == "succeeded"

    # Converting the merged draft creates exactly one canonical recipe.
    convert_response = client.post(f"{draft_base}/{draft_id}/convert", json={})
    assert convert_response.status_code == 200, convert_response.get_data(as_text=True)
    recipe = convert_response.get_json()
    recipe_id = recipe["id"]
    assert recipe["name"] == "同名早餐"
    assert "用户补充：小火慢煎" in recipe["description"]
    item_names = {item["name"] for item in recipe["items"]}
    assert {"鸡蛋", "面粉", "盐"} <= item_names

    recipes = client.get(recipe_base).get_json()
    same_name_recipes = [r for r in recipes if r["name"] == "同名早餐"]
    assert len(same_name_recipes) == 1
    assert same_name_recipes[0]["id"] == recipe_id

    # A second conversion/retry-save is idempotent and cannot create a twin.
    second_convert = client.post(f"{draft_base}/{draft_id}/convert", json={})
    assert second_convert.status_code == 200
    assert second_convert.get_json()["id"] == recipe_id
    recipes = client.get(recipe_base).get_json()
    assert len([r for r in recipes if r["name"] == "同名早餐"]) == 1

    # The canonical recipe's ingredients are bound to the default shopping
    # list through the normal recipe-items endpoint.
    shopping_lists = client.get(
        f"/api/household/{household_id}/shoppinglist"
    ).get_json()
    shopping_list = next(
        item for item in shopping_lists if item["id"] == shoppinglist_id
    )
    recipe_items = [
        {
            "id": item["id"],
            "name": item["name"],
            "description": item["description"],
            "optional": item["optional"],
        }
        for item in recipe["items"]
        if not item["optional"]
    ]
    add_items_response = client.post(
        f"/api/shoppinglist/{shoppinglist_id}/recipeitems",
        json={"items": recipe_items},
    )
    assert add_items_response.status_code == 200, add_items_response.get_data(
        as_text=True
    )

    shopping_lists = client.get(
        f"/api/household/{household_id}/shoppinglist"
    ).get_json()
    shopping_list = next(
        item for item in shopping_lists if item["id"] == shoppinglist_id
    )
    shopping_names = {item["name"] for item in shopping_list["items"]}
    assert {"鸡蛋", "面粉"} <= shopping_names
    assert "盐" not in shopping_names

    # A manually created recipe without a link remains ordinary and does not
    # participate in URL draft identity/deduplication.
    manual_response = client.post(
        recipe_base,
        json={"name": "无链接手工食谱", "description": "1. 手工步骤", "items": []},
    )
    assert manual_response.status_code == 200, manual_response.get_data(as_text=True)
    manual_recipe = manual_response.get_json()
    assert not manual_recipe.get("source")

    drafts = client.get(draft_base).get_json()
    assert len(drafts) == 1
    assert drafts[0]["id"] == draft_id

    recipes = client.get(recipe_base).get_json()
    recipe_names = {recipe["name"] for recipe in recipes}
    assert "同名早餐" in recipe_names
    assert "无链接手工食谱" in recipe_names
