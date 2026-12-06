import 'package:flutter_test/flutter_test.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/item.dart';
import 'package:kitchenowl/models/shoppinglist.dart';
import 'package:kitchenowl/services/offline_shoppinglist_merger.dart';
import 'package:kitchenowl/services/transactions/shoppinglist.dart';

const householdA = Household(id: 1);
const householdB = Household(id: 2);
const listA = ShoppingList(id: 10, name: 'Groceries');
const listB = ShoppingList(id: 20, name: 'Neighbours');

ShoppinglistItem _item(
  String name, {
  int? id,
  String description = '',
}) =>
    ShoppinglistItem(id: id, name: name, description: description);

TransactionShoppingListAddItem _add(
  Household household,
  ShoppingList list,
  Item item,
) =>
    TransactionShoppingListAddItem(
      household: household,
      shoppinglist: list,
      item: item,
    );

TransactionShoppingListRemoveItem _remove(
  Household household,
  ShoppingList list,
  ShoppinglistItem item,
) =>
    TransactionShoppingListRemoveItem(
      household: household,
      shoppinglist: list,
      item: item,
    );

void main() {
  group('applyLocally - offline view of a single device', () {
    test('same-name additions accumulate quantities instead of overwriting',
        () {
      final result = OfflineShoppingListMerger.applyLocally(
        household: householdA,
        shoppingLists: [
          listA.copyWith(items: [_item('Milk', id: 1)]),
        ],
        transactions: [
          _add(householdA, listA,
              const ItemWithDescription(name: 'Milk', description: '2x')),
        ],
      );

      expect(result.single.items, hasLength(1));
      expect(result.single.items.single.name, 'Milk');
      expect(
        (result.single.items.single as ItemWithDescription).description,
        '3x',
      );
    });

    test('checking an item off removes it even with a concurrent addition',
        () {
      final result = OfflineShoppingListMerger.applyLocally(
        household: householdA,
        shoppingLists: [
          listA.copyWith(items: [_item('Milk', id: 1)]),
        ],
        transactions: [
          _add(householdA, listA,
              const ItemWithDescription(name: 'Milk', description: '2x')),
          _remove(householdA, listA, _item('Milk', id: 1)),
        ],
      );

      expect(result.single.items, isEmpty);
    });

    test('removal wins regardless of transaction ordering', () {
      final result = OfflineShoppingListMerger.applyLocally(
        household: householdA,
        shoppingLists: [
          listA.copyWith(items: [_item('Milk', id: 1)]),
        ],
        transactions: [
          _remove(householdA, listA, _item('Milk', id: 1)),
          _add(householdA, listA,
              const ItemWithDescription(name: 'Milk', description: '2x')),
        ],
      );

      expect(result.single.items, isEmpty);
    });

    test('a new offline item is appended', () {
      final result = OfflineShoppingListMerger.applyLocally(
        household: householdA,
        shoppingLists: [
          listA.copyWith(items: [_item('Milk', id: 1)]),
        ],
        transactions: [
          _add(householdA, listA, const ItemWithDescription(name: 'Bread')),
        ],
      );

      expect(result.single.items.map((e) => e.name), ['Milk', 'Bread']);
    });

    test('operations of another household never leak into the local lists',
        () {
      final result = OfflineShoppingListMerger.applyLocally(
        household: householdA,
        shoppingLists: [
          listA.copyWith(items: [_item('Milk', id: 1)]),
        ],
        transactions: [
          _add(householdB, listB, const ItemWithDescription(name: 'Butter')),
          _remove(householdB, listB, _item('Milk', id: 1)),
        ],
      );

      expect(result.single.items.map((e) => e.name), ['Milk']);
    });
  });

  group('reconcile - two phones reconnecting', () {
    /// Reproduces the reported scenario:
    /// phone 1 checks Milk off, phone 2 adds "Milk, 2x" while both are
    /// offline in the supermarket.
    test('completion mark survives and quantity is preserved on reconnect',
        () {
      // Server state after reconnect: phone 1's removal was replayed first,
      // so the server no longer lists Milk. Phone 2's add is still queued.
      final serverLists = [
        listA.copyWith(items: [_item('Eggs', id: 2, description: '6')]),
      ];

      final pending = [
        _remove(householdA, listA, _item('Milk', id: 1)),
        _add(householdA, listA,
            const ItemWithDescription(name: 'Milk', description: '2x')),
      ];

      final result = OfflineShoppingListMerger.reconcile(
        household: householdA,
        serverLists: serverLists,
        transactions: pending,
      );

      final names = result.shoppingLists.single.items.map((e) => e.name);
      // The completion mark is sticky: Milk must not come back as not-bought.
      expect(names, isNot(contains('Milk')));
      expect(names, contains('Eggs'));
    });

    test('two offline additions merge additively with the server item', () {
      // Server still has Milk (e.g. only phone 2 replayed so far).
      final serverLists = [
        listA.copyWith(items: [_item('Milk', id: 1, description: '1x')]),
      ];

      final pending = [
        _add(householdA, listA,
            const ItemWithDescription(name: 'Milk', description: '2x')),
        _add(householdA, listA,
            const ItemWithDescription(name: 'Milk', description: '3x')),
      ];

      final result = OfflineShoppingListMerger.reconcile(
        household: householdA,
        serverLists: serverLists,
        transactions: pending,
      );

      final milk = result.shoppingLists.single.items.single;
      expect(milk.name, 'Milk');
      // 1x from the server plus the two offline additions (2x + 3x).
      expect((milk as ItemWithDescription).description, '6x');
    });

    test('an unknown offline item is added when the server lacks it', () {
      // Another device removed Milk on the server, but this device queued a
      // genuinely new offline addition which must still be synced.
      final serverLists = [listA.copyWith(items: const [])];

      final pending = [
        _add(householdA, listA,
            const ItemWithDescription(name: 'Bread', description: '2x')),
      ];

      final result = OfflineShoppingListMerger.reconcile(
        household: householdA,
        serverLists: serverLists,
        transactions: pending,
      );

      final items = result.shoppingLists.single.items;
      expect(items.map((e) => e.name), ['Bread']);
      expect((items.single as ItemWithDescription).description, '2x');
    });

    test('household B pending operations do not leak into household A', () {
      final serverLists = [
        listA.copyWith(items: [_item('Milk', id: 1)]),
      ];

      final pending = [
        _add(householdB, listB, const ItemWithDescription(name: 'Butter')),
        _remove(householdB, listB, _item('Milk', id: 1)),
      ];

      final result = OfflineShoppingListMerger.reconcile(
        household: householdA,
        serverLists: serverLists,
        transactions: pending,
      );

      expect(result.shoppingLists.single.items.map((e) => e.name), ['Milk']);
    });

    test('unknown offline items are added and known ones merged', () {
      final serverLists = [
        listA.copyWith(items: [_item('Milk', id: 1, description: '1x')]),
      ];

      final pending = [
        _add(householdA, listA,
            const ItemWithDescription(name: 'Milk', description: '1x')),
        _add(householdA, listA, const ItemWithDescription(name: 'Bread')),
      ];

      final result = OfflineShoppingListMerger.reconcile(
        household: householdA,
        serverLists: serverLists,
        transactions: pending,
      );

      final items = result.shoppingLists.single.items;
      expect(items.map((e) => e.name), ['Milk', 'Bread']);
      expect(
        (items.firstWhere((e) => e.name == 'Milk') as ItemWithDescription)
            .description,
        '2x',
      );
    });
  });
}
