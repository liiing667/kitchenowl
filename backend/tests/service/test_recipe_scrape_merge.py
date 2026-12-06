from app.service.recipe_scrape_merge import (
    merge_scrape_payload,
    normalize_scrape_url,
    scrape_url_fingerprint,
)


def test_normalize_scrape_url_matches_tracking_and_fragment_retries():
    first = "https://Example.com/Recipe/Chocolate-Cake/?utm_source=feed#steps"
    retry = "https://example.com/Recipe/Chocolate-Cake?utm_campaign=retry"

    assert normalize_scrape_url(first) == normalize_scrape_url(retry)
    assert scrape_url_fingerprint(first) == scrape_url_fingerprint(retry)
    assert normalize_scrape_url("example.com/recipe/1") == "http://example.com/recipe/1"


def test_empty_retry_does_not_overwrite_confirmed_steps_or_item_binding():
    existing = {
        "recipe": {
            "id": None,
            "name": "同名早餐",
            "description": "1. 用户确认的第一步：打散鸡蛋\n2. 用户补充：小火慢煎",
            "source": "https://recipe.example/breakfast",
            "time": 12,
        },
        "items": {
            "鸡蛋 2个": {
                "id": 7,
                "name": "鸡蛋",
                "description": "2个",
                "optional": False,
            },
            "面粉 100g": {"name": "面粉", "description": "100 g", "optional": False},
        },
    }
    retry = {
        "recipe": {
            "name": "同名早餐",
            "description": (
                "1. 网站步骤：打散鸡蛋\n2. 网站步骤：倒入平底锅\n3. 网站步骤：撒盐"
            ),
            "source": "https://recipe.example/breakfast",
            "time": 20,
        },
        "items": {
            "鸡蛋 2个": {"name": "鸡蛋", "description": "2个", "optional": False},
            "面粉 100g": {"name": "面粉", "description": "100 g", "optional": False},
            "盐 1g": {"name": "盐", "description": "1 g", "optional": True},
        },
    }

    merged, report = merge_scrape_payload(
        existing,
        retry,
        edited_fields=["description", "name"],
        edited_item_keys=["鸡蛋 2个"],
    )

    description = merged["recipe"]["description"]
    assert "用户确认的第一步：打散鸡蛋" in description
    assert "用户补充：小火慢煎" in description
    assert "倒入平底锅" in description
    assert "description" in report["recipe"]["preserved_fields"]

    egg = merged["items"]["鸡蛋 2个"]
    assert egg["id"] == 7
    assert egg["name"] == "鸡蛋"
    assert "鸡蛋 2个" in report["items"]["preserved_item_keys"]
    assert "盐 1g" in merged["items"]


def test_blank_incoming_payload_keeps_existing_draft():
    existing = {
        "recipe": {"name": "Keep Me", "description": "1. Keep this step"},
        "items": {"flour": {"name": "flour", "description": "100 g"}},
    }
    merged, _ = merge_scrape_payload(
        existing,
        {"recipe": {"name": "", "description": ""}, "items": {}},
    )

    assert merged["recipe"]["name"] == "Keep Me"
    assert merged["recipe"]["description"] == "1. Keep this step"
    assert merged["items"]["flour"] == {"name": "flour", "description": "100 g"}
