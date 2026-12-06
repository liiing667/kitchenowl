import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/item.dart';
import 'package:kitchenowl/models/shoppinglist.dart';
import 'package:kitchenowl/services/offline_shoppinglist_merger.dart';
import 'package:kitchenowl/services/storage/mem_storage.dart';
import 'package:kitchenowl/services/transactions/shoppinglist.dart';

const household = Household(id: 1);
const otherHousehold = Household(id: 2);
const list = ShoppingList(id: 10, name: 'Groceries');
const otherList = ShoppingList(id: 20, name: 'Neighbours');

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  // Each test gets a fresh application-support directory so the persistent
  // transaction/cache files of one scenario cannot leak into the next.
  late Directory cacheDir;

  setUp(() async {
    cacheDir =
        await Directory.systemTemp.createTemp('kitchenowl_offline');
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('plugins.flutter.io/path_provider'),
      (_) async => cacheDir.path,
    );
  });

  tearDown(() async {
    if (await cacheDir.exists()) {
      await cacheDir.delete(recursive: true);
    }
  });

  setUp(() async {
    await MemStorage.getInstance().writeShoppingLists(household, [
      list.copyWith(items: const [
        ShoppinglistItem(id: 1, name: 'Milk'),
        ShoppinglistItem(id: 2, name: 'Eggs', description: '6'),
      ]),
    ]);
    await MemStorage.getInstance().writeShoppingLists(otherHousehold, [
      otherList.copyWith(items: const [
        ShoppinglistItem(id: 3, name: 'Butter'),
      ]),
    ]);
  });

  test('phone A check-off and phone B quantity add reconcile additively',
      () async {
    // Each phone has its own local cache. Phone A ticks Milk off, phone B
    // adds a quantity of 2x to its own still-cached Milk entry.
    final phoneA = TransactionShoppingListRemoveItem(
      household: household,
      shoppinglist: list,
      item: const ShoppinglistItem(id: 1, name: 'Milk'),
    );
    final phoneB = TransactionShoppingListAddItem(
      household: household,
      shoppinglist: list,
      item: const ItemWithDescription(name: 'Milk', description: '2x'),
    );

    final phoneAView = OfflineShoppingListMerger.applyLocally(
      household: household,
      shoppingLists: [
        list.copyWith(items: const [
          ShoppinglistItem(id: 1, name: 'Milk'),
          ShoppinglistItem(id: 2, name: 'Eggs', description: '6'),
        ]),
      ],
      transactions: [phoneA],
    );
    final phoneBView = OfflineShoppingListMerger.applyLocally(
      household: household,
      shoppingLists: [
        list.copyWith(items: const [
          ShoppinglistItem(id: 1, name: 'Milk'),
          ShoppinglistItem(id: 2, name: 'Eggs', description: '6'),
        ]),
      ],
      transactions: [phoneB],
    );

    expect(phoneAView.first.items.map((e) => e.name), ['Eggs']);
    final milkOnB = phoneBView.first.items
        .singleWhere((e) => e.name == 'Milk') as ItemWithDescription;
    expect(milkOnB.description, '3x');

    // On reconnect the server already replayed phone A's removal, so Milk is
    // gone from the authoritative state. Reconciliation must keep it gone.
    final reconciled = OfflineShoppingListMerger.reconcile(
      household: household,
      serverLists: [
        list.copyWith(items: const [
          ShoppinglistItem(id: 2, name: 'Eggs', description: '6'),
        ]),
      ],
      transactions: [phoneA, phoneB],
    );

    final names =
        reconciled.shoppingLists.first.items.map((e) => e.name).toList();
    expect(names, isNot(contains('Milk')));
    expect(names, ['Eggs']);
  });

  test('same-name additions accumulate quantities in the local cache',
      () async {
    await TransactionShoppingListAddItem(
      household: household,
      shoppinglist: list,
      item: const ItemWithDescription(name: 'Milk', description: '2x'),
    ).runLocal();

    final cached =
        (await MemStorage.getInstance().readShoppingLists(household))!;
    final milk = cached.first.items.singleWhere((e) => e.name == 'Milk');
    // Original empty description counts as 1x, plus the offline 2x.
    expect((milk as ItemWithDescription).description, '3x');
  });

  test('offline operations of another household stay isolated', () async {
    final result = OfflineShoppingListMerger.applyLocally(
      household: household,
      shoppingLists:
          (await MemStorage.getInstance().readShoppingLists(household))!,
      transactions: [
        TransactionShoppingListAddItem(
          household: otherHousehold,
          shoppinglist: otherList,
          item: const ItemWithDescription(name: 'Cheese'),
        ),
        TransactionShoppingListRemoveItem(
          household: otherHousehold,
          shoppinglist: otherList,
          item: const ShoppinglistItem(id: 3, name: 'Butter'),
        ),
      ],
    );

    expect(
      result.first.items.map((e) => e.name),
      ['Milk', 'Eggs'],
    );
  });

  test('a pending offline add is folded into the server list on reconnect',
      () {
    // The server still knows Milk with 1x; this device queued another 2x
    // offline. Reconciliation accumulates to 3x instead of overwriting.
    final result = OfflineShoppingListMerger.reconcile(
      household: household,
      serverLists: [
        list.copyWith(items: const [
          ShoppinglistItem(id: 1, name: 'Milk', description: '1x'),
          ShoppinglistItem(id: 2, name: 'Eggs', description: '6'),
        ]),
      ],
      transactions: [
        TransactionShoppingListAddItem(
          household: household,
          shoppinglist: list,
          item: const ItemWithDescription(name: 'Milk', description: '2x'),
        ),
      ],
    );

    final items = result.shoppingLists.first.items;
    expect(items.map((e) => e.name), ['Milk', 'Eggs']);
    expect(
      (items.singleWhere((e) => e.name == 'Milk') as ItemWithDescription)
          .description,
      '3x',
    );
  });
}
