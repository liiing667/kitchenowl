from datetime import datetime, timezone
import pytest


def test_meal_planning_basic(user_client_with_household, household_id, planned_recipe):
    """Test basic meal planning operations"""
    # Get planned meals and verify the recipe is there
    response = user_client_with_household.get(f"/api/household/{household_id}/planner")
    assert response.status_code == 200
    planned_meals = response.get_json()
    print(f"planned meals: {planned_meals}")

    assert len(planned_meals) == 1
    assert any(meal["recipe"]["id"] == planned_recipe for meal in planned_meals)


def test_meal_planning_cooking_date_field(
    user_client_with_household, household_id, planned_recipe
):
    """Test basic meal planning operations"""
    # Get planned meals and verify the recipe is there
    response = user_client_with_household.get(f"/api/household/{household_id}/planner")
    assert response.status_code == 200
    planned_meals = response.get_json()
    actual = datetime.fromtimestamp(
        planned_meals[0]["cooking_date"] / 1000, timezone.utc
    ).replace(tzinfo=None)
    expected = datetime.fromtimestamp(pytest.FIX_DATETIME / 1000, None)
    assert actual == expected


def test_meal_planning_remove_by_datetime(
    user_client_with_household, household_id, planned_recipe
):
    """Test removing meals from plan"""
    # Remove from meal plan
    response = user_client_with_household.delete(
        f"/api/household/{household_id}/planner/recipe/{planned_recipe}",
        json={"cooking_date": pytest.FIX_DATETIME},
    )
    assert response.status_code == 200

    # Verify removal
    response = user_client_with_household.get(f"/api/household/{household_id}/planner")
    assert response.status_code == 200
    planned_meals = response.get_json()
    assert not any(meal["recipe"]["id"] == planned_recipe for meal in planned_meals)


def test_recent_planned_recipes(
    user_client_with_household, household_id, planned_recipe
):
    """Test getting recently planned recipes"""
    # First remove the recipe from the plan
    response = user_client_with_household.delete(
        f"/api/household/{household_id}/planner/recipe/{planned_recipe}",
        json={"cooking_date": pytest.FIX_DATETIME},
    )
    assert response.status_code == 200

    # Now get recent recipes - should include our recently dropped recipe
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner/recent-recipes"
    )
    assert response.status_code == 200
    recent_recipes = response.get_json()
    assert len(recent_recipes) > 0
    assert any(recipe["id"] == planned_recipe for recipe in recent_recipes)


def test_replace_planned_recipe_swaps_reference_on_same_date(
    user_client_with_household, household_id, planned_recipe
):
    """Replacing a weekly meal swaps the date slot reference atomically."""
    # Create a second recipe (recipe B) with its own ingredients.
    new_recipe_data = {
        "name": "Replacement Recipe B",
        "description": "Recipe used to replace recipe A",
        "yields": 2,
        "time": 20,
        "items": [{"name": "replacement ingredient", "description": "300 g"}],
    }
    response = user_client_with_household.post(
        f"/api/household/{household_id}/recipe", json=new_recipe_data
    )
    assert response.status_code == 200, response.get_json()
    new_recipe_id = response.get_json()["id"]

    # The old recipe A is planned at the fixed date.
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner"
    )
    assert response.status_code == 200
    plans = response.get_json()
    assert any(meal["recipe"]["id"] == planned_recipe for meal in plans)

    # Perform the one meal replacement on the same date.
    response = user_client_with_household.post(
        f"/api/household/{household_id}/planner/replace",
        json={
            "old_recipe_id": planned_recipe,
            "new_recipe_id": new_recipe_id,
            "cooking_date": pytest.FIX_DATETIME,
        },
    )
    assert response.status_code == 200, response.get_json()
    replaced = response.get_json()
    assert replaced["recipe"]["id"] == new_recipe_id
    assert replaced["replacement"]["old_recipe_id"] == planned_recipe
    assert replaced["replacement"]["new_recipe_id"] == new_recipe_id
    assert replaced["week_key"]

    # The weekly plan page now references B on that date and no longer A.
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner"
    )
    assert response.status_code == 200
    plans = response.get_json()
    assert any(meal["recipe"]["id"] == new_recipe_id for meal in plans)
    assert not any(meal["recipe"]["id"] == planned_recipe for meal in plans)


def test_replace_planned_recipe_missing_slot_returns_404(
    user_client_with_household, household_id, recipe_with_items
):
    """Replacing a date without the old reference is a not-found error."""
    response = user_client_with_household.post(
        f"/api/household/{household_id}/recipe",
        json={
            "name": "Another Recipe",
            "items": [{"name": "another item", "description": "1 个"}],
        },
    )
    assert response.status_code == 200
    other_recipe_id = response.get_json()["id"]

    response = user_client_with_household.post(
        f"/api/household/{household_id}/planner/replace",
        json={
            "old_recipe_id": recipe_with_items,
            "new_recipe_id": other_recipe_id,
            "cooking_date": pytest.FIX_DATETIME,
        },
    )
    assert response.status_code == 404


def test_suggested_recipes(user_client_with_household, household_id, recipe_with_items):
    """Test recipe suggestions functionality"""
    # Get suggested recipes
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner/suggested-recipes"
    )
    assert response.status_code == 200
    suggested_recipes = response.get_json()
    assert isinstance(suggested_recipes, list)  # Should return a list, even if empty

    # Refresh suggestions
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner/refresh-suggested-recipes"
    )
    assert response.status_code == 200
    refreshed_suggestions = response.get_json()
    assert isinstance(refreshed_suggestions, list)
