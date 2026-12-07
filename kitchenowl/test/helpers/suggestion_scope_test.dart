import 'package:flutter_test/flutter_test.dart';
import 'package:kitchenowl/enums/shoppinglist_sorting.dart';
import 'package:kitchenowl/helpers/suggestion_scope.dart';
import 'package:kitchenowl/models/category.dart';
import 'package:kitchenowl/models/item.dart';

void main() {
  group("SuggestionScope", () {
    test("parses the canonical epoch format", () {
      final scope = SuggestionScope.tryParse(
        "h69077-c11-l201-v024cb0e75d9cdd6b",
      );

      expect(scope, isNotNull);
      expect(scope!.householdId, 69077);
      expect(scope.categoryId, 11);
      expect(scope.shoppinglistId, 201);
      expect(scope.catalogVersion, "024cb0e75d9cdd6b");
      expect(scope.epoch, "h69077-c11-l201-v024cb0e75d9cdd6b");
    });

    test("rejects malformed epochs", () {
      expect(SuggestionScope.tryParse(null), isNull);
      expect(SuggestionScope.tryParse(""), isNull);
      expect(SuggestionScope.tryParse("not-a-scope"), isNull);
    });

    test("detects cross household responses", () {
      final scope = SuggestionScope.tryParse("h69078-c1-l2-vabc")!;
      expect(scope.isCrossHousehold(69077), isTrue);
      expect(scope.isCrossHousehold(69078), isFalse);
    });

    test("detects stale scopes after category or version changes", () {
      final oldScope = SuggestionScope.tryParse(
        "h69077-c11-l201-voldversion000000",
      )!;
      final newScope = SuggestionScope.tryParse(
        "h69077-c11-l201-vnewversion000000",
      )!;
      final movedCategory = SuggestionScope.tryParse(
        "h69077-c12-l201-vnewversion000000",
      )!;

      expect(oldScope.isStale(newScope), isTrue);
      expect(oldScope.isStale(movedCategory), isTrue);
      expect(oldScope.isStale(oldScope), isFalse);
    });
  });

  group("SuggestionScopeFingerprint", () {
    final categories = const [
      Category(id: 11, name: "Shelf", ordering: 0),
    ];

    test("changes when a category is renamed or reordered", () {
      final items = const [
        Item(id: 1, name: "Milk"),
      ];
      final before = SuggestionScopeFingerprint.catalogVersion(
        items: items,
        categories: categories,
      );
      final after = SuggestionScopeFingerprint.catalogVersion(
        items: items,
        categories: const [Category(id: 11, name: "Renamed shelf", ordering: 3)],
      );

      expect(before, isNot(after));
    });

    test("changes when an item moves to another category", () {
      final before = SuggestionScopeFingerprint.catalogVersion(
        items: const [Item(id: 1, name: "Milk")],
        categories: categories,
      );
      final after = SuggestionScopeFingerprint.catalogVersion(
        items: const [
          Item(id: 1, name: "Milk", category: Category(id: 12, name: "X")),
        ],
        categories: const [
          Category(id: 11, name: "Shelf", ordering: 0),
          Category(id: 12, name: "X", ordering: 1),
        ],
      );

      expect(before, isNot(after));
    });

    test("is isolated per household input", () {
      final versionA = SuggestionScopeFingerprint.scopeFor(
        householdId: 69077,
        items: const [Item(id: 1, name: "Milk")],
        categories: categories,
      );
      final versionB = SuggestionScopeFingerprint.scopeFor(
        householdId: 69078,
        items: const [Item(id: 2, name: "Tofu")],
        categories: const [Category(id: 12, name: "Other", ordering: 0)],
      );

      expect(versionA.householdId, 69077);
      expect(versionB.householdId, 69078);
      expect(versionA.isStale(versionB), isTrue);
    });
  });

  group("AsyncGenerationGuard", () {
    test("drops older out of order responses", () {
      final guard = AsyncGenerationGuard();
      final first = guard.begin();
      final second = guard.begin();

      expect(guard.isStale(first), isTrue);
      expect(guard.isCurrent(second), isTrue);
      expect(guard.isCurrent(first), isFalse);
    });
  });

  group("manual ordering", () {
    test("keeps manual ordering priority over the algorithm", () {
      final items = [
        const Item(name: "Milk", ordering: 1),
        const Item(name: "Bread", ordering: 9, manualOrdering: 1),
      ];

      ShoppinglistSorting.sortShoppinglistItems(
        items,
        ShoppinglistSorting.algorithmic,
      );

      expect(items.map((e) => e.name).toList(), ["Bread", "Milk"]);
    });
  });
}
