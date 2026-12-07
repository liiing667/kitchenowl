import 'dart:convert';

import 'package:kitchenowl/models/category.dart';
import 'package:kitchenowl/models/item.dart';

/// Scope of a purchase-history driven suggestion run.
///
/// A scope binds the household, the currently selected category, the shopping
/// list and a fingerprint of the user-visible item/category catalog. Results
/// of an older scope are diagnostic data on the server and must never be
/// displayed after switching household or changing the category.
class SuggestionScope {
  final int householdId;
  final int categoryId;
  final int shoppinglistId;
  final String catalogVersion;

  const SuggestionScope({
    required this.householdId,
    this.categoryId = 0,
    this.shoppinglistId = 0,
    required this.catalogVersion,
  });

  /// Parse the `X-Suggestion-Scope` response header.
  ///
  /// Format: `h<household>-c<category>-l<shoppinglist>-v<version>`.
  static SuggestionScope? tryParse(String? epoch) {
    if (epoch == null || epoch.isEmpty) return null;
    final parts = epoch.split('-');
    final values = <String, String>{};
    for (final part in parts) {
      if (part.length < 2) return null;
      values[part.substring(0, 1)] = part.substring(1);
    }
    if (!values.containsKey('h') ||
        !values.containsKey('c') ||
        !values.containsKey('l') ||
        !values.containsKey('v')) {
      return null;
    }
    return SuggestionScope(
      householdId: int.parse(values['h']!),
      categoryId: int.parse(values['c']!),
      shoppinglistId: int.parse(values['l']!),
      catalogVersion: values['v']!,
    );
  }

  String get epoch =>
      'h$householdId-c$categoryId-l$shoppinglistId-v$catalogVersion';

  /// Whether this scope belongs to another household. Such responses must
  /// never be rendered: purchase history is sensitive per household.
  bool isCrossHousehold(int currentHouseholdId) =>
      householdId != currentHouseholdId;

  /// Whether a response with [other] is stale relative to this scope.
  bool isStale(SuggestionScope? other) {
    if (other == null) return true;
    return other.householdId != householdId ||
        other.categoryId != categoryId ||
        other.shoppinglistId != shoppinglistId ||
        other.catalogVersion != catalogVersion;
  }

  @override
  bool operator ==(Object other) =>
      other is SuggestionScope &&
      other.householdId == householdId &&
      other.categoryId == categoryId &&
      other.shoppinglistId == shoppinglistId &&
      other.catalogVersion == catalogVersion;

  @override
  int get hashCode => Object.hash(
        householdId,
        categoryId,
        shoppinglistId,
        catalogVersion,
      );

  @override
  String toString() => epoch;
}

/// Builds a stable fingerprint of the user-visible catalog.
///
/// Only fields the user can observe and edit participate: item id/name/
/// category/manual ordering and category id/name/ordering. The
/// algorithmically computed item ordering and support values are excluded so
/// that the nightly ordering job does not invalidate suggestion runs.
class SuggestionScopeFingerprint {
  static String catalogVersion({
    required List<Item> items,
    required List<Category> categories,
  }) {
    final itemSnapshot = items
        .map((item) => [
              item.id ?? 0,
              item.name,
              item.category?.id ?? 0,
              item.manualOrdering ?? 0,
            ])
        .toList()
      ..sort((a, b) => (a[0] as int).compareTo(b[0] as int));
    final categorySnapshot = categories
        .map((category) => [
              category.id ?? 0,
              category.name,
              category.ordering,
            ])
        .toList()
      ..sort((a, b) => (a[0] as int).compareTo(b[0] as int));

    final payload = jsonEncode({
      'items': itemSnapshot,
      'categories': categorySnapshot,
    });
    // A short deterministic hash is sufficient for version comparison.
    var hash = 0x811c9dc5;
    for (final codeUnit in payload.codeUnits) {
      hash = (hash ^ codeUnit) & 0xffffffff;
      hash = (hash * 0x01000193) & 0xffffffff;
    }
    return hash.toRadixString(16).padLeft(8, '0');
  }

  static SuggestionScope scopeFor({
    required int householdId,
    required List<Item> items,
    required List<Category> categories,
    int categoryId = 0,
    int shoppinglistId = 0,
  }) {
    return SuggestionScope(
      householdId: householdId,
      categoryId: categoryId,
      shoppinglistId: shoppinglistId,
      catalogVersion: catalogVersion(
        items: items,
        categories: categories,
      ),
    );
  }
}

/// Guards asynchronous responses against out-of-order completion.
///
/// Every new request increments the generation. A response that completes for
/// an older generation is stale and must be dropped instead of overwriting the
/// state of a newer request (for example after fast typing or a household
/// switch).
class AsyncGenerationGuard {
  int _generation = 0;

  int begin() => ++_generation;

  bool isCurrent(int generation) => generation == _generation;

  bool isStale(int generation) => generation < _generation;

  int get current => _generation;
}
