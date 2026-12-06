import 'package:flutter_test/flutter_test.dart';
import 'package:kitchenowl/helpers/weekly_plan_sync.dart';

WeekPlanRecord _rec({
  required String week,
  required String date,
  required int rev,
  required int recipe,
  required int item,
  required String name,
  String desc = '',
  int version = 1,
}) =>
    WeekPlanRecord(
      weekKey: week,
      weekVersion: version,
      cookingDate: date,
      slotRevision: rev,
      recipeId: recipe,
      itemId: item,
      itemName: name,
      description: desc,
    );

void main() {
  group('isoWeekKey', () {
    test('anchors the December 2026 cross-week boundary', () {
      expect(isoWeekKey(DateTime(2026, 12, 7)), '2026-W50'); // Monday
      expect(isoWeekKey(DateTime(2026, 12, 9)), '2026-W50'); // Wednesday
      expect(isoWeekKey(DateTime(2026, 12, 13)), '2026-W50'); // Sunday
      expect(isoWeekKey(DateTime(2026, 12, 14)), '2026-W51'); // Monday
      expect(isoWeekKey(DateTime(2026, 1, 1)), '2026-W01');
      expect(isoWeekKey(DateTime(2025, 12, 29)), '2026-W01');
    });
  });

  group('mergeSameWeekRecords', () {
    final w50A = [
      _rec(week: '2026-W50', date: '2026-12-09', rev: 1, recipe: 101,
          item: 201, name: '牛腩', desc: '500 g'),
      _rec(week: '2026-W50', date: '2026-12-09', rev: 1, recipe: 101,
          item: 202, name: '番茄', desc: '4 个'),
    ];

    final w50B = [
      _rec(week: '2026-W50', date: '2026-12-09', rev: 2, recipe: 102,
          item: 205, name: '鸡胸肉', desc: '400 g', version: 4),
      _rec(week: '2026-W50', date: '2026-12-09', rev: 2, recipe: 102,
          item: 206, name: '蘑菇', desc: '250 g', version: 4),
    ];

    final w51 = [
      _rec(week: '2026-W51', date: '2026-12-14', rev: 1, recipe: 105,
          item: 211, name: '面条', desc: '300 g'),
      _rec(week: '2026-W51', date: '2026-12-14', rev: 1, recipe: 105,
          item: 212, name: '青菜', desc: '200 g'),
    ];

    test('replaces the old slot revision with the new recipe on reread', () {
      final result = mergeSameWeekRecords(
        local: w50A,
        incoming: w50B,
        currentWeekKey: '2026-W50',
        incomingWeekKey: '2026-W50',
        incomingVersion: 4,
        knownWeekVersion: 3,
      );
      expect(result.ignoredStaleVersion, isFalse);
      expect(result.supersededSlotRecords, 2);
      final names = result.mergedRecords.map((r) => r.itemName).toList();
      expect(names, containsAll(['鸡胸肉', '蘑菇']));
      expect(names, isNot(contains('牛腩')));
      expect(names, isNot(contains('番茄')));
    });

    test('repeated identical read de-duplicates rows', () {
      final first = mergeSameWeekRecords(
        local: const [],
        incoming: w50B,
        currentWeekKey: '2026-W50',
        incomingWeekKey: '2026-W50',
        incomingVersion: 4,
      );
      final second = mergeSameWeekRecords(
        local: first.mergedRecords,
        incoming: w50B,
        currentWeekKey: '2026-W50',
        incomingWeekKey: '2026-W50',
        incomingVersion: 4,
        knownWeekVersion: 4,
      );
      expect(second.dedupedRecords, 2);
      expect(second.mergedRecords.length, 2);
    });

    test('rejects an older week version payload', () {
      final result = mergeSameWeekRecords(
        local: w50B,
        incoming: w50A,
        currentWeekKey: '2026-W50',
        incomingWeekKey: '2026-W50',
        incomingVersion: 1,
        knownWeekVersion: 4,
      );
      expect(result.ignoredStaleVersion, isTrue);
      expect(result.mergedRecords.map((r) => r.itemName), ['鸡胸肉', '蘑菇']);
    });

    test('cross-week reread merges only the current week records', () {
      final result = mergeSameWeekRecords(
        local: w50A,
        incoming: w51,
        currentWeekKey: '2026-W51',
        incomingWeekKey: '2026-W51',
        incomingVersion: 1,
      );
      expect(result.acceptedWeekKey, '2026-W51');
      expect(result.ignoredOtherWeekRecords, 2);
      expect(result.mergedRecords.map((r) => r.weekKey), ['2026-W51', '2026-W51']);
      final names = result.mergedRecords.map((r) => r.itemName).toList();
      expect(names, ['面条', '青菜']); // sorted by item id: 211 before 212
      expect(names, isNot(contains('牛腩')));
    });

    test('reading another week as history does not change current view', () {
      final result = mergeSameWeekRecords(
        local: w51,
        incoming: w50B,
        currentWeekKey: '2026-W51',
        incomingWeekKey: '2026-W50',
        incomingVersion: 4,
      );
      expect(result.acceptedWeekKey, isNull);
      expect(result.mergedRecords, w51);
    });

    test('legacy union merge would keep previous week quantities', () {
      final legacy = legacyUnionMerge([w50A, w51]);
      final names = legacy.map((r) => r.itemName).toList();
      expect(names, contains('牛腩'));
      expect(names, contains('面条'));
    });
  });
}
