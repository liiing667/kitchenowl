import 'package:kitchenowl/app.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/services/transaction.dart';
import 'package:kitchenowl/services/api/api_service.dart';
import 'package:kitchenowl/services/offline_shoppinglist_merger.dart';
import 'package:kitchenowl/services/storage/mem_storage.dart';
import 'package:kitchenowl/services/storage/transaction_storage.dart';
import 'package:kitchenowl/services/transactions/shoppinglist.dart';

class TransactionHandler {
  static TransactionHandler? _instance;

  TransactionHandler.internal();

  static TransactionHandler getInstance() {
    _instance ??= TransactionHandler.internal();

    return _instance!;
  }

  Future<void> runOpenTransactions() async {
    if (ApiService.getInstance().isConnected()) {
      List<Transaction> transactions =
          await TransactionStorage.getInstance().readTransactions();

      final now = DateTime.now();
      List<Transaction> openTransactions = [];
      for (final t in transactions) {
        if (t is! ErrorTransaction && t.timestamp.difference(now).inDays < 3) {
          dynamic res = await t.runOnline();
          if (res == null || (res is bool && !res)) {
            openTransactions.add(t);
          }
        }
      }
      await _reconcileOfflineShoppingLists(openTransactions);
      TransactionStorage.getInstance().setTransaction(openTransactions);
    }
  }

  /// Reconciles still-pending offline shopping list transactions with the
  /// authoritative server state at item level.
  ///
  /// This prevents the classic "last write wins" loss after reconnecting:
  /// quantities of same-name additions are accumulated and items checked off
  /// offline stay checked off. Each household is reconciled independently so
  /// offline operations can never leak across households.
  Future<void> _reconcileOfflineShoppingLists(
    List<Transaction> openTransactions,
  ) async {
    final shoppingTransactions = openTransactions
        .where(_isShoppingListTransaction)
        .toList();
    if (shoppingTransactions.isEmpty) return;

    final householdIds = <int>{};
    for (final t in shoppingTransactions) {
      final id = _householdIdOf(t);
      if (id != null) householdIds.add(id);
    }

    for (final householdId in householdIds) {
      final household = Household(id: householdId);
      final serverLists =
          await ApiService.getInstance().getShoppingLists(household);
      if (serverLists == null) continue;

      final result = OfflineShoppingListMerger.reconcile(
        household: household,
        serverLists: serverLists,
        transactions: shoppingTransactions,
      );
      await MemStorage.getInstance()
          .writeShoppingLists(household, result.shoppingLists);
    }
  }

  static int? _householdIdOf(Transaction t) {
    if (!_isShoppingListTransaction(t)) return null;
    return (t as dynamic).household.id as int?;
  }

  static bool _isShoppingListTransaction(Transaction t) =>
      t is TransactionShoppingListAddItem ||
      t is TransactionShoppingListRemoveItem ||
      t is TransactionShoppingListRemoveItems ||
      t is TransactionShoppingListUpdateItem ||
      t is TransactionShoppingListAddRecipeItems;

  Future<T> runTransaction<T>(
    Transaction<T> t, {
    bool forceOffline = false,
    bool saveTransaction = true,
  }) async {
    forceOffline = forceOffline || App.isForcedOffline;
    if (!ApiService.getInstance().isConnected()) {
      await ApiService.getInstance().refresh();
    }
    if (!forceOffline && ApiService.getInstance().isConnected()) {
      T? res = await t.runOnline();
      if (res != null && (res is! bool || res)) return res;
    }
    if (t.saveTransaction && saveTransaction) {
      await TransactionStorage.getInstance().addTransaction(t);
    }

    return t.runLocal();
  }
}
