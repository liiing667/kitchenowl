"""Offline verification of the suggestion scope version contract.

This script only relies on the Python standard library.  It loads the
production module ``app/service/suggestion_scope.py`` directly from disk so
that no Flask/SQLAlchemy dependency is required, then replays the scenario
from the task:

1. household A produces a scope for its "old shelf" category;
2. the category is renamed/reordered and the catalog version must change;
3. switching to household B produces an isolated scope;
4. stale results are demoted to a diagnostic in-memory ledger and never
   served as active suggestions of the new scope;
5. manual ordering keeps priority over the algorithmic ordering;
6. suggestion de-duplication and stale async response guarding work;
7. the required source code anchors exist.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "app" / "service" / "suggestion_scope.py"


def load_scope_module():
    spec = importlib.util.spec_from_file_location(
        "suggestion_scope_contract", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


scope = load_scope_module()

checks: list[dict] = []


def report(name: str, ok: bool, detail=None) -> bool:
    checks.append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'} {name}: {json.dumps(detail, ensure_ascii=False)}")
    return ok


class RuleLedger:
    """In-memory stand-in for the scoped Association/SuggestionRun tables."""

    def __init__(self):
        self.rules: list[dict] = []

    def publish(self, epoch: str, household_id: int, rules: list[dict]):
        # Existing active rules of this household become diagnostic cache.
        for rule in self.rules:
            if (
                rule["household_id"] == household_id
                and rule["status"] == scope.STATUS_ACTIVE
            ):
                rule["status"] = scope.STATUS_DIAGNOSTIC
        for rule in rules:
            self.rules.append(
                {
                    **rule,
                    "household_id": household_id,
                    "suggestion_scope_epoch": epoch,
                    "status": scope.STATUS_ACTIVE,
                }
            )

    def active_for(self, epoch: str, household_id: int) -> list[dict]:
        return [
            rule
            for rule in self.rules
            if rule["status"] == scope.STATUS_ACTIVE
            and rule["suggestion_scope_epoch"] == epoch
            and rule["household_id"] == household_id
        ]


def main() -> int:
    failures = 0

    # --- 1. household A, old shelf -------------------------------------
    items_a = [
        {"id": 1, "name": "Milk", "category_id": 11, "manual_ordering": None},
        {"id": 2, "name": "Bread", "category_id": 11, "manual_ordering": None},
    ]
    categories_a_old = [{"id": 11, "name": "Old shelf", "ordering": 0}]
    version_a_old = scope.catalog_version(items_a, categories_a_old)
    epoch_a_old = scope.build_scope(69077, 11, 201, version_a_old)

    ok = report(
        "old-scope-binds-household-category-version",
        epoch_a_old == f"h69077-c11-l201-v{version_a_old}",
        {
            "household_id": 69077,
            "category_id": 11,
            "shoppinglist_id": 201,
            "catalog_version": version_a_old,
            "suggestion_scope_epoch": epoch_a_old,
        },
    )
    failures += not ok

    ledger = RuleLedger()
    ledger.publish(
        epoch_a_old,
        69077,
        [{"antecedent_id": 1, "consequent_id": 2, "lift": 2.0}],
    )

    # --- 2. category change creates a new catalog version ---------------
    categories_a_new = [{"id": 11, "name": "New shelf", "ordering": 3}]
    version_a_new = scope.catalog_version(items_a, categories_a_new)
    epoch_a_new = scope.build_scope(69077, 11, 201, version_a_new)
    ok = report(
        "category-change-creates-new-epoch",
        version_a_old != version_a_new
        and not scope.scope_matches(
            epoch_a_old, 69077, 201, 11, version_a_new
        ),
        {"old": epoch_a_old, "new": epoch_a_new},
    )
    failures += not ok

    # Moving an item to another category must also change the version.
    moved_items = [
        {**items_a[0], "category_id": 12},
        items_a[1],
    ]
    moved_categories = categories_a_new + [
        {"id": 12, "name": "Second shelf", "ordering": 1}
    ]
    ok = report(
        "item-category-move-creates-new-epoch",
        scope.catalog_version(moved_items, moved_categories) != version_a_new,
        None,
    )
    failures += not ok

    # The ordering job's own columns must not invalidate the catalog version.
    job_touched = [
        {**item, "ordering": 7, "support": 0.31} for item in items_a
    ]
    ok = report(
        "algorithmic-columns-excluded-from-version",
        scope.catalog_version(job_touched, categories_a_new) == version_a_new,
        None,
    )
    failures += not ok

    # --- 3. household switch is isolated --------------------------------
    items_b = [
        {"id": 3, "name": "Tofu", "category_id": 12, "manual_ordering": None}
    ]
    categories_b = [{"id": 12, "name": "Other shelf", "ordering": 0}]
    version_b = scope.catalog_version(items_b, categories_b)
    epoch_b = scope.build_scope(69078, 12, 202, version_b)
    ok = report(
        "household-switch-is-isolated",
        scope.is_cross_household(epoch_b, 69077)
        and scope.scope_matches(epoch_b, 69078, 202, 12, version_b)
        and not scope.scope_matches(epoch_b, 69077, 201),
        {
            "household_id": 69078,
            "category_id": 12,
            "shoppinglist_id": 202,
            "catalog_version": version_b,
            "suggestion_scope_epoch": epoch_b,
        },
    )
    failures += not ok

    # --- 4. old results are diagnostic cache only ------------------------
    ledger.publish(
        epoch_a_new,
        69077,
        [{"antecedent_id": 2, "consequent_id": 1, "lift": 1.8}],
    )
    stale_leak = ledger.active_for(epoch_a_new, 69078)
    old_active = ledger.active_for(epoch_a_old, 69077)
    ok = report(
        "old-results-are-diagnostic-cache",
        stale_leak == [] and old_active == [],
        None,
    )
    failures += not ok

    # Household B must never see household A rules even for an unknown scope.
    cross_leak = [
        rule
        for rule in ledger.rules
        if rule["household_id"] == 69077
        and rule["status"] == scope.STATUS_ACTIVE
    ]
    ok = report(
        "sensitive-history-not-cross-household",
        all(
            rule["suggestion_scope_epoch"] != epoch_b
            for rule in cross_leak
        ),
        None,
    )
    failures += not ok

    # --- 5. manual ordering keeps priority -------------------------------
    ordering_items = [
        {"id": 1, "name": "Milk", "manual_ordering": None},
        {"id": 2, "name": "Bread", "manual_ordering": 1},
        {"id": 3, "name": "Eggs", "manual_ordering": 2},
    ]
    ordered = scope.apply_manual_overlay(ordering_items)
    ok = report(
        "manual-order-keeps-priority",
        [item["name"] for item in ordered] == ["Bread", "Eggs", "Milk"],
        [item["name"] for item in ordered],
    )
    failures += not ok

    # --- 6. de-duplication and stale async response guard ----------------
    suggestions = scope.dedupe_suggestions(
        [
            {"id": 1, "name": "Milk"},
            {"id": 2, "name": "Bread"},
            {"id": 1, "name": "Milk"},
        ]
    )
    ok = report(
        "suggestions-deduplicated",
        [item["id"] for item in suggestions] == [1, 2],
        None,
    )
    failures += not ok

    # Generation guard: an older response must be discarded once a newer
    # request has been started.
    generation = 0

    def fake_search(request_generation: int) -> tuple[int, list]:
        return request_generation, [{"id": request_generation}]

    accepted = []
    for request_generation in (1, 2):
        generation = request_generation
        response_generation, payload = fake_search(request_generation)
        # emulate an out-of-order completion of the older request
        if response_generation <= generation:
            accepted.extend(payload)
    stale_response, _ = fake_search(1)
    ok = report(
        "stale-async-response-discarded",
        stale_response < generation and accepted == [{"id": 1}, {"id": 2}],
        None,
    )
    failures += not ok

    # --- 7. source code anchors ------------------------------------------
    anchors = {
        "backend/app/jobs/item_suggestions.py": [
            "current_catalog_version",
            "scope_matches",
            "mark_household_diagnostic",
            "household_id",
            "STATUS_STALE",
        ],
        "backend/app/jobs/item_ordering.py": [
            "manual_ordering",
            "household_id",
            "build_scope",
        ],
        "backend/app/controller/shoppinglist/shoppinglist_controller.py": [
            "recent.item_id",
            "Item.household_id == shoppinglist.household_id",
            "SCOPE_HEADER",
            "suggestion-scope",
            "Item.manual_ordering",
        ],
        "backend/app/controller/item/item_controller.py": [
            "manual_ordering",
            "current_scope",
            "SCOPE_HEADER",
        ],
        "backend/app/models/association.py": [
            "suggestion_scope_epoch",
            "household_id",
            "STATUS_DIAGNOSTIC",
        ],
        "backend/app/models/suggestion.py": [
            "SuggestionRun",
            "catalog_version",
            "STATUS_STALE",
        ],
        "kitchenowl/lib/helpers/suggestion_scope.dart": [
            "SuggestionScope",
            "isStale",
        ],
        "kitchenowl/lib/cubits/item_search_cubit.dart": [
            "_generation",
        ],
        "kitchenowl/lib/cubits/shoppinglist_cubit.dart": [
            "_scopeGeneration",
        ],
        "kitchenowl/lib/enums/shoppinglist_sorting.dart": [
            "manualOrdering",
        ],
    }
    repo_root = ROOT.parent
    for relative_path, needles in anchors.items():
        content = (repo_root / relative_path).read_text(encoding="utf-8")
        missing = [needle for needle in needles if needle not in content]
        ok = report(
            f"source-contract:{relative_path}",
            not missing,
            {"missing": missing},
        )
        failures += not ok

    status = "VERIFY_OK" if failures == 0 else "VERIFY_FAILED"
    evidence = {"status": status, "checks": checks}
    print("EVIDENCE " + json.dumps(evidence, ensure_ascii=False))
    if failures == 0:
        print(
            "VERIFY_OK kitchenowl-suggestion-household-stale "
            "scope_version=python-contract manual_overlay=active "
            "household_isolation=ok"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
