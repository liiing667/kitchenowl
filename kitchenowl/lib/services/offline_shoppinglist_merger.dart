import 'package:collection/collection.dart';
import 'package:kitchenowl/helpers/item_name.dart';
import 'package:kitchenowl/helpers/offline_description_merger.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/item.dart';
import 'package:kitchenowl/models/shoppinglist.dart';
import 'package:kitchenowl/services/transactions/shoppinglist.dart';

/// Result of reconciling a device's pending offline transactions with the
/// authoritative shopping list state returned by the server after reconnect.
class OfflineMergeResult {
  /// The merged shopping lists that should be shown to the user immediately.
  final List<ShoppingList> shoppingLists;

  const OfflineMergeResult({
    required this.shoppingLists,
  });
}

/// Merges pending offline shopping list transactions with server state at the
/// granularity of individual list items instead of replacing whole lists.
///
/// Two properties are guaranteed:
///  * additive state: adding the same item twice (e.g. `Milk` and
///    `Milk, 2x`) accumulates quantities instead of the last write winning;
///  * completion marks: an item that was checked off on any device stays off
///    the list even if another device queued an addition for it.
///
/// All operations are scoped to a single [household], so pending offline
/// operations from another household can never leak into the merged result.
abstract class OfflineShoppingListMerger {
  static bool _isShoppingListTransaction(dynamic t) =>
      t is TransactionShoppingListAddItem ||
      t is TransactionShoppingListRemoveItem ||
      t is TransactionShoppingListRemoveItems ||
      t is TransactionShoppingListUpdateItem ||
      t is TransactionShoppingListAddRecipeItems;

  static int? _householdIdOf(dynamic t) {
    if (!_isShoppingListTransaction(t)) return null;
    return (t as dynamic).household.id as int?;
  }

  static int? _shoppinglistIdOf(dynamic t) {
    if (!_isShoppingListTransaction(t)) return null;
    return (t as dynamic).shoppinglist.id as int?;
  }

  /// Applies the local effects of [transactions] to a cached snapshot.
  ///
  /// This is the single source of truth for the local, offline view of a
  /// shopping list. Same-name additions are merged additively and removals
  /// (checking an item off) always win over concurrent additions.
  static List<ShoppingList> applyLocally({
    required Household household,
    required List<ShoppingList> shoppingLists,
    required List<dynamic> transactions,
  }) {
    final result = shoppingLists
        .map((list) => list.copyWith(
              items: List.of(list.items),
              recentItems: List.of(list.recentItems),
            ))
        .toList();

    for (final transaction in transactions) {
      if (!_isShoppingListTransaction(transaction)) continue;
      // Household isolation: never touch another household's cached lists.
      if (_householdIdOf(transaction) != household.id) continue;

      final list = result.firstWhereOrNull(
        (l) => l.id == _shoppinglistIdOf(transaction),
      );
      if (list == null) continue;

      if (transaction is TransactionShoppingListAddItem) {
        _addItem(list, transaction.item);
      } else if (transaction is TransactionShoppingListUpdateItem) {
        _updateItemDescription(list, transaction);
      } else if (transaction is TransactionShoppingListRemoveItem) {
        _removeItem(list, transaction.item);
      } else if (transaction is TransactionShoppingListRemoveItems) {
        for (final item in transaction.items) {
          _removeItem(list, item);
        }
      } else if (transaction is TransactionShoppingListAddRecipeItems) {
        for (final item in transaction.items) {
          _addItem(list, item);
        }
      }
    }

    return result;
  }

  /// Reconciles freshly fetched [serverLists] with the device's pending
  /// [transactions] after a reconnect.
  static OfflineMergeResult reconcile({
    required Household household,
    required List<ShoppingList> serverLists,
    required List<dynamic> transactions,
  }) {
    final scoped = transactions
        .where((t) =>
            _isShoppingListTransaction(t) && _householdIdOf(t) == household.id)
        .toList();

    final merged = serverLists
        .map((list) => list.copyWith(
              items: List.of(list.items),
              recentItems: List.of(list.recentItems),
            ))
        .toList();

    // Names that any offline transaction marked as completed. Completion is
    // sticky: a checked-off item may not be resurrected by an addition.
    final removedByList = <int, Set<String>>{};
    // Additive descriptions accumulated offline, keyed by list and item name.
    final addedByList = <int, Map<String, Item>>{};

    for (final transaction in scoped) {
      final listId = _shoppinglistIdOf(transaction);
      if (listId == null) continue;

      if (transaction is TransactionShoppingListRemoveItem) {
        removedByList
            .putIfAbsent(listId, () => <String>{})
            .add(normalizeItemName(transaction.item.name));
      } else if (transaction is TransactionShoppingListRemoveItems) {
        final set = removedByList.putIfAbsent(listId, () => <String>{});
        for (final item in transaction.items) {
          set.add(normalizeItemName(item.name));
        }
      } else if (transaction is TransactionShoppingListAddItem) {
        addedByList
            .putIfAbsent(listId, () => <String, Item>{})
            .accumulate(transaction.item);
      } else if (transaction is TransactionShoppingListAddRecipeItems) {
        final map = addedByList.putIfAbsent(listId, () => <String, Item>{});
        for (final item in transaction.items) {
          map.accumulate(item);
        }
      } else if (transaction is TransactionShoppingListUpdateItem) {
        addedByList
            .putIfAbsent(listId, () => <String, Item>{})
            .accumulate(ItemWithDescription.fromItem(
              item: transaction.item,
              description: transaction.description,
            ));
      }
    }

    for (final list in merged) {
      final listId = list.id;
      if (listId == null) continue;
      final removedNames = removedByList[listId] ?? const <String>{};
      final additions = addedByList[listId] ?? const <String, Item>{};

      // 1. Preserve completion marks: drop anything checked off offline that
      //      the server (or another device) still lists.
      if (removedNames.isNotEmpty) {
        list.items.removeWhere(
          (item) => removedNames.contains(normalizeItemName(item.name)),
        );
      }

      // 2. Fold additive offline contributions into the remaining server
      //      items and queue anything the server does not know about yet.
      additions.forEach((key, offlineItem) {
        final existing = list.items.firstWhereOrNull(
          (item) => normalizeItemName(item.name) == key,
        );
        final offlineDescription = offlineItem is ItemWithDescription
            ? (offlineItem as ItemWithDescription).description
            : '';
        if (existing != null) {
          final index = list.items.indexOf(existing);
          final serverDescription = existing is ItemWithDescription
              ? (existing as ItemWithDescription).description
              : '';
          list.items[index] = ShoppinglistItem.fromItem(
            item: existing,
            description: OfflineDescriptionMerger.merge(
              serverDescription,
              offlineDescription,
            ),
          );
        } else if (!removedNames.contains(key)) {
          list.items.add(ShoppinglistItem.fromItem(item: offlineItem));
          list.recentItems
              .removeWhere((e) => normalizeItemName(e.name) == key);
        }
      });
    }

    return OfflineMergeResult(shoppingLists: merged);
  }

  static void _addItem(ShoppingList list, Item item) {
    final name = normalizeItemName(item.name);
    final index =
        list.items.indexWhere((e) => normalizeItemName(e.name) == name);
    if (index < 0) {
      list.items.add(ShoppinglistItem.fromItem(item: item));
      list.recentItems
          .removeWhere((e) => normalizeItemName(e.name) == name);
      return;
    }

    final existing = list.items[index];
    final existingDescription = existing is ItemWithDescription
        ? (existing as ItemWithDescription).description
        : '';
    final addedDescription = item is ItemWithDescription
        ? (item as ItemWithDescription).description
        : '';
    list.items[index] = ShoppinglistItem.fromItem(
      item: existing,
      description: OfflineDescriptionMerger.merge(
        existingDescription,
        addedDescription,
      ),
    );
  }

  static void _updateItemDescription(
    ShoppingList list,
    TransactionShoppingListUpdateItem transaction,
  ) {
    final index = list.items.indexWhere((e) => e.id == transaction.item.id);
    if (index >= 0) {
      list.items[index] = list.items[index]
          .copyWith(description: transaction.description);
    } else if (transaction.description.isNotEmpty) {
      _addItem(
        list,
        ItemWithDescription.fromItem(
          item: transaction.item,
          description: transaction.description,
        ),
      );
    }
  }

  static void _removeItem(ShoppingList list, ShoppinglistItem item) {
    final name = normalizeItemName(item.name);
    list.items.removeWhere((e) => normalizeItemName(e.name) == name);
    list.recentItems.removeWhere((e) => normalizeItemName(e.name) == name);
    list.recentItems.insert(0, ItemWithDescription.fromItem(item: item));
  }
}

/// Accumulates offline additions under their normalized item name, merging
/// descriptions additively when the same item was added multiple times.
extension OfflineItemAccumulation on Map<String, Item> {
  void accumulate(Item item) {
    final key = normalizeItemName(item.name);
    final existing = this[key];
    if (existing == null) {
      this[key] = item;
      return;
    }
    final existingDescription = existing is ItemWithDescription
        ? (existing as ItemWithDescription).description
        : '';
    final addedDescription = item is ItemWithDescription
        ? (item as ItemWithDescription).description
        : '';
    this[key] = ItemWithDescription.fromItem(
      item: existing,
      description: OfflineDescriptionMerger.merge(
        existingDescription,
        addedDescription,
      ),
    );
  }
}
