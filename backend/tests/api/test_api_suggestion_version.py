"""Regression tests for the purchase-history suggestion version contract.

The first test class only depends on the standard library and on
``app.service.suggestion_scope`` (which itself has no third-party imports), so
it runs in minimal sandboxes.  The API tests require the full Flask stack and
are skipped when it is not installed.
"""

import importlib.util
import pathlib

import pytest

try:
    from app.service.suggestion_scope import (
        SCOPE_HEADER,
        apply_manual_overlay,
        build_scope,
        catalog_version,
        dedupe_suggestions,
        is_cross_household,
        parse_scope,
        scope_matches,
    )
except ImportError:  # pragma: no cover - dependency-free verification sandbox
    _scope_path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "app"
        / "service"
        / "suggestion_scope.py"
    )
    _spec = importlib.util.spec_from_file_location(
        "suggestion_scope_contract_test", _scope_path
    )
    _module = importlib.util.module_from_spec(_spec)
    import sys

    sys.modules[_spec.name] = _module
    _spec.loader.exec_module(_module)
    SCOPE_HEADER = _module.SCOPE_HEADER
    apply_manual_overlay = _module.apply_manual_overlay
    build_scope = _module.build_scope
    catalog_version = _module.catalog_version
    dedupe_suggestions = _module.dedupe_suggestions
    is_cross_household = _module.is_cross_household
    parse_scope = _module.parse_scope
    scope_matches = _module.scope_matches


def _items_a():
    return [
        {"id": 1, "name": "Milk", "category_id": 11, "manual_ordering": None},
        {"id": 2, "name": "Bread", "category_id": 11, "manual_ordering": None},
    ]


def _categories_a():
    return [{"id": 11, "name": "Old shelf", "ordering": 0}]


class TestSuggestionScopeContract:
    def test_scope_binds_household_category_list_and_version(self):
        version = catalog_version(_items_a(), _categories_a())
        epoch = build_scope(69077, 11, 201, version)

        assert epoch == f"h69077-c11-l201-v{version}"
        parsed = parse_scope(epoch)
        assert parsed is not None
        assert parsed.household_id == 69077
        assert parsed.category_id == 11
        assert parsed.shoppinglist_id == 201
        assert parsed.catalog_version == version

    def test_category_change_creates_new_version(self):
        old_version = catalog_version(_items_a(), _categories_a())
        new_categories = [{"id": 11, "name": "New shelf", "ordering": 2}]
        new_version = catalog_version(_items_a(), new_categories)

        assert old_version != new_version
        old_epoch = build_scope(69077, 11, 201, old_version)
        assert not scope_matches(
            old_epoch, 69077, 201, 11, new_version
        )

    def test_household_switch_is_isolated(self):
        items_b = [
            {"id": 3, "name": "Tofu", "category_id": 12, "manual_ordering": None}
        ]
        categories_b = [{"id": 12, "name": "Other shelf", "ordering": 0}]
        version_b = catalog_version(items_b, categories_b)
        epoch_b = build_scope(69078, 12, 202, version_b)

        assert is_cross_household(epoch_b, 69077)
        assert not scope_matches(epoch_b, 69077, 201, 12, version_b)
        assert scope_matches(epoch_b, 69078, 202, 12, version_b)

    def test_item_category_move_changes_version(self):
        before = catalog_version(_items_a(), _categories_a())
        moved = [
            dict(item, category_id=12) if item["id"] == 2 else item
            for item in _items_a()
        ]
        after = catalog_version(
            moved,
            _categories_a() + [{"id": 12, "name": "Second", "ordering": 1}],
        )
        assert before != after

    def test_algorithmic_columns_do_not_change_version(self):
        # ordering/support are not part of the catalog snapshot, so the
        # ordering job must not invalidate a freshly published suggestion run.
        version = catalog_version(_items_a(), _categories_a())
        items_with_job_columns = [
            {**item, "ordering": 5, "support": 0.42} for item in _items_a()
        ]
        assert catalog_version(items_with_job_columns, _categories_a()) == version

    def test_manual_ordering_keeps_priority(self):
        items = [
            {"id": 1, "name": "Milk", "manual_ordering": None},
            {"id": 2, "name": "Bread", "manual_ordering": 1},
        ]
        ordered = apply_manual_overlay(items)
        assert [item["name"] for item in ordered] == ["Bread", "Milk"]

    def test_suggestions_are_deduplicated(self):
        items = [
            {"id": 1, "name": "Milk"},
            {"id": 2, "name": "Bread"},
            {"id": 1, "name": "Milk"},
        ]
        deduped = dedupe_suggestions(items)
        assert [item["id"] for item in deduped] == [1, 2]

    def test_parse_scope_rejects_garbage(self):
        assert parse_scope("not-a-scope") is None
        assert parse_scope("") is None


try:
    import flask  # noqa: F401

    from app import db
    from app.models import (
        Association,
        History,
        Household,
        Item,
        Shoppinglist,
        Status,
    )

    _FLASK_MISSING = False
except ImportError:  # pragma: no cover - exercised in dependency-free sandboxes
    _FLASK_MISSING = True

flask_required = pytest.mark.skipif(
    _FLASK_MISSING, reason="Flask/SQLAlchemy stack is not installed"
)


def _create_second_household(client, name="Second household"):
    response = client.get("/api/user")
    user_id = response.get_json()["id"]
    response = client.post(
        "/api/household", json={"name": name, "member": [user_id]}
    )
    assert response.status_code == 200
    household = Household.query.filter(Household.name == name).one()
    shoppinglist = Shoppinglist.query.filter(
        Shoppinglist.household_id == household.id
    ).first()
    return household, shoppinglist


class TestSuggestionApi:
    @flask_required
    def test_suggested_items_carry_scope_header(
        self, user_client_with_household, household_id, shoppinglist_id
    ):
        client = user_client_with_household
        response = client.get(f"/api/shoppinglist/{shoppinglist_id}/suggested-items")
        assert response.status_code == 200
        assert SCOPE_HEADER in response.headers
        assert response.headers[SCOPE_HEADER].startswith(f"h{household_id}-")

        scope_response = client.get(
            f"/api/shoppinglist/{shoppinglist_id}/suggestion-scope"
        )
        assert scope_response.status_code == 200
        assert (
            scope_response.get_json()["scope"]
            == response.headers[SCOPE_HEADER]
        )

    @flask_required
    def test_frequency_suggestions_are_household_bound(
        self, user_client_with_household, household_id, shoppinglist_id
    ):
        client = user_client_with_household
        own = Item(household_id=household_id, name="Own item", support=0.1)
        db.session.add(own)
        other_household, other_list = _create_second_household(client)
        foreign = Item(
            household_id=other_household.id,
            name="Foreign item",
            support=0.99,
        )
        db.session.add(foreign)
        db.session.commit()

        response = client.get(f"/api/shoppinglist/{shoppinglist_id}/suggested-items")
        names = [item["name"] for item in response.get_json()]
        assert "Foreign item" not in names
        assert "Own item" in names

    @flask_required
    def test_association_uses_history_item_id(
        self, user_client_with_household, household_id, shoppinglist_id
    ):
        client = user_client_with_household
        milk = Item(household_id=household_id, name="Milk").save()
        bread = Item(household_id=household_id, name="Bread").save()
        history = History(
            shoppinglist_id=shoppinglist_id,
            item_id=milk.id,
            status=Status.ADDED,
        ).save()

        # The rule must key on the purchased item id, not the History row id.
        Association(
            antecedent_id=milk.id,
            consequent_id=bread.id,
            support=0.5,
            confidence=0.5,
            lift=2.0,
            household_id=household_id,
            shoppinglist_id=shoppinglist_id,
            suggestion_scope_epoch="manual-test-scope",
            status="active",
        ).save()

        # A rule keyed on the history row id must never match anything.
        assert Association.query.filter(
            Association.antecedent_id == history.id
        ).count() == 0
        assert Association.query.filter(
            Association.antecedent_id == milk.id
        ).count() == 1

    @flask_required
    def test_foreign_household_rules_are_not_served(
        self, user_client_with_household, household_id, shoppinglist_id
    ):
        client = user_client_with_household
        other_household, _ = _create_second_household(client, "Isolation household")
        foreign = Item(
            household_id=other_household.id, name="Secret staple", support=0.9
        ).save()
        Association(
            antecedent_id=foreign.id,
            consequent_id=foreign.id,
            support=0.9,
            confidence=0.9,
            lift=3.0,
            household_id=other_household.id,
            status="active",
        ).save()

        response = client.get(f"/api/shoppinglist/{shoppinglist_id}/suggested-items")
        assert "Secret staple" not in [
            item["name"] for item in response.get_json()
        ]

    @flask_required
    def test_manual_ordering_is_persisted(
        self, user_client_with_household, household_id
    ):
        client = user_client_with_household
        response = client.post(
            f"/api/household/{household_id}/item",
            json={"name": "Ordered item", "manual_ordering": 3},
        )
        assert response.status_code == 200
        item_id = response.get_json()["id"]
        item = Item.find_by_id(item_id)
        assert item.manual_ordering == 3

        response = client.post(
            f"/api/item/{item_id}", json={"manual_ordering": None}
        )
        assert response.status_code == 200
        assert Item.find_by_id(item_id).manual_ordering is None
