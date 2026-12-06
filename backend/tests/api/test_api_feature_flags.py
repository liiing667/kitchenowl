"""Tests for household feature flag synchronization and enforcement.

Scenario (cross-device "family feature switch" flow):
1. An admin disables the planner feature.
2. Another member must not be able to submit new meal entries, while the
   existing meal plan entries stay readable (data is retained).
3. Re-enabling the feature allows new entries again.
4. Every household update is broadcast to the household socket room so that
   all devices can refresh their cached household version.
"""

from unittest.mock import patch

import pytest


def test_planner_disabled_blocks_new_meal_but_keeps_existing_data(
    user_client_with_household, household_id, planned_recipe
):
    # The planned recipe exists before the feature is disabled
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner",
    )
    assert response.status_code == 200
    assert len(response.get_json()) == 1

    # Admin disables the planner feature
    response = user_client_with_household.post(
        f"/api/household/{household_id}",
        json={"planner_feature": False},
    )
    assert response.status_code == 200
    assert response.get_json()["planner_feature"] is False

    # Existing entries remain available (data retention)
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner",
    )
    assert response.status_code == 200
    planned_meals = response.get_json()
    assert len(planned_meals) == 1
    assert any(
        meal["recipe"]["id"] == planned_recipe for meal in planned_meals
    )

    # Submitting a new meal is rejected by the API
    response = user_client_with_household.post(
        f"/api/household/{household_id}/planner/recipe",
        json={
            "recipe_id": planned_recipe,
            "cooking_date": pytest.FIX_DATETIME + 86_400_000,
        },
    )
    assert response.status_code == 403

    # Removing an existing entry still works (read/remove access retained)
    response = user_client_with_household.delete(
        f"/api/household/{household_id}/planner/recipe/{planned_recipe}",
        json={"cooking_date": pytest.FIX_DATETIME},
    )
    assert response.status_code == 200


def test_planner_re_enabled_allows_new_meals(
    user_client_with_household, household_id, recipe_with_items
):
    # Disable then re-enable the planner feature
    response = user_client_with_household.post(
        f"/api/household/{household_id}",
        json={"planner_feature": False},
    )
    assert response.status_code == 200

    response = user_client_with_household.post(
        f"/api/household/{household_id}/planner/recipe",
        json={
            "recipe_id": recipe_with_items,
            "cooking_date": pytest.FIX_DATETIME + 86_400_000,
        },
    )
    assert response.status_code == 403

    response = user_client_with_household.post(
        f"/api/household/{household_id}",
        json={"planner_feature": True},
    )
    assert response.status_code == 200
    assert response.get_json()["planner_feature"] is True

    response = user_client_with_household.post(
        f"/api/household/{household_id}/planner/recipe",
        json={
            "recipe_id": recipe_with_items,
            "cooking_date": pytest.FIX_DATETIME + 86_400_000,
        },
    )
    assert response.status_code == 200

    # The new entry was actually persisted after re-enabling
    response = user_client_with_household.get(
        f"/api/household/{household_id}/planner",
    )
    assert response.status_code == 200
    assert len(response.get_json()) == 1


def test_household_update_emits_socket_event_to_household_room(
    user_client_with_household, household_id
):
    with patch(
        "app.controller.household.household_controller.socketio.emit"
    ) as mock_emit:
        response = user_client_with_household.post(
            f"/api/household/{household_id}",
            json={"planner_feature": False, "name": "Renamed Household"},
        )
        assert response.status_code == 200

        mock_emit.assert_called_once()
        event_name, payload = mock_emit.call_args.args[0], mock_emit.call_args.args[1]
        assert event_name == "household:update"
        assert payload["household"]["planner_feature"] is False
        assert payload["household"]["name"] == "Renamed Household"
        assert (
            mock_emit.call_args.kwargs["to"]
            == f"household/{household_id}"
        )


def test_expenses_disabled_blocks_new_expense(
    user_client_with_household, household_id
):
    user_id = user_client_with_household.get("/api/user").get_json()["id"]
    response = user_client_with_household.post(
        f"/api/household/{household_id}",
        json={"expenses_feature": False},
    )
    assert response.status_code == 200

    response = user_client_with_household.post(
        f"/api/household/{household_id}/expense",
        json={
            "name": "Dinner",
            "amount": 12.5,
            "paid_by": {"id": user_id},
            "paid_for": [{"id": user_id, "factor": 1}],
        },
    )
    assert response.status_code == 403

    # Existing data stays readable
    response = user_client_with_household.get(
        f"/api/household/{household_id}/expense",
    )
    assert response.status_code == 200
    assert response.get_json() == []
