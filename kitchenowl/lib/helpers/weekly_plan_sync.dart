/// Week-scoped merge rules for the weekly plan / shopping quantity sync.
///
/// This is the client-side counterpart of
/// `backend/app/util/weekly_plan_sync.py`.  When a second phone re-reads the
/// planner/shopping sync stream (for example after an overnight week
/// boundary), records are merged only when they belong to the same ISO week
/// version lineage:
///
/// * records tagged with another week are kept as history but never merged
///   into the current week's shopping view;
/// * an incoming week snapshot older than the device's known week version is
///   rejected;
/// * within a week, a replaced meal slot is represented by its highest
///   `slotRevision` only, so the old recipe's ingredient quantities do not
///   survive the A -> B replacement;
/// * identical rows from repeated reads are de-duplicated so quantities do
///   not double.
library;

/// A week-scoped plan ingredient record held by a device.
class WeekPlanRecord {
  final String weekKey;
  final int weekVersion;
  final String cookingDate; // ISO `yyyy-MM-dd`
  final int slotRevision;
  final int recipeId;
  final int itemId;
  final String itemName;
  final String description;

  const WeekPlanRecord({
    required this.weekKey,
    required this.weekVersion,
    required this.cookingDate,
    required this.slotRevision,
    required this.recipeId,
    required this.itemId,
    required this.itemName,
    required this.description,
  });

  Map<String, dynamic> toJson() => {
        'week_key': weekKey,
        'week_version': weekVersion,
        'cooking_date': cookingDate,
        'slot_revision': slotRevision,
        'recipe_id': recipeId,
        'item_id': itemId,
        'item_name': itemName,
        'description': description,
      };

  factory WeekPlanRecord.fromJson(Map<String, dynamic> json) => WeekPlanRecord(
        weekKey: json['week_key'] as String,
        weekVersion: (json['week_version'] as num?)?.toInt() ?? 1,
        cookingDate: json['cooking_date'] as String,
        slotRevision: (json['slot_revision'] as num?)?.toInt() ?? 1,
        recipeId: (json['recipe_id'] as num).toInt(),
        itemId: (json['item_id'] as num).toInt(),
        itemName: json['item_name'] as String? ?? json['name'] as String? ?? '',
        description: json['description'] as String? ?? '',
      );

  /// Identity used to de-duplicate repeated reads of one slot revision.
  String get dedupeKey =>
      '$weekKey|$cookingDate|$slotRevision|$itemId';
}

/// Result of [mergeSameWeekRecords].
class WeekMergeResult {
  final List<WeekPlanRecord> mergedRecords;
  final String currentWeekKey;
  final String? acceptedWeekKey;
  final int? acceptedVersion;
  final int ignoredOtherWeekRecords;
  final bool ignoredStaleVersion;
  final int supersededSlotRecords;
  final int dedupedRecords;

  const WeekMergeResult({
    required this.mergedRecords,
    required this.currentWeekKey,
    required this.acceptedWeekKey,
    required this.acceptedVersion,
    required this.ignoredOtherWeekRecords,
    required this.ignoredStaleVersion,
    required this.supersededSlotRecords,
    required this.dedupedRecords,
  });
}

/// Return the ISO-8601 week key (`yyyy-Www`) for [date].
///
/// The ISO week date is determined with the Thursday rule: the first week of
/// a year is the week containing its first Thursday.
String isoWeekKey(DateTime date) {
  final d = DateTime.utc(date.year, date.month, date.day);
  // Thursday of the current week (Monday-based): weekday Mon=1 .. Sun=7.
  final thursday = d.add(Duration(days: (4 - d.weekday) % 7));
  final isoYear = thursday.year;
  // Monday of week 1 of the ISO year: Monday of the week containing Jan 4.
  final jan4 = DateTime.utc(isoYear, 1, 4);
  final firstMonday = jan4.subtract(Duration(days: jan4.weekday - 1));
  final week = ((d.difference(firstMonday).inDays) ~/ 7) + 1;
  return '${isoYear.toString().padLeft(4, '0')}-W${week.toString().padLeft(2, '0')}';
}

/// Merge a device's local records with an incoming re-read using the
/// same-week / same-version rule.
///
/// [local] are the device's cached/queued records (may span several weeks);
/// [incoming] is the authoritative payload records for [incomingWeekKey] at
/// [incomingVersion]; [currentWeekKey] is the week the device is displaying;
/// [knownWeekVersion] is the newest week version the device already applied
/// for the incoming week (0 when unknown).
WeekMergeResult mergeSameWeekRecords({
  required List<WeekPlanRecord> local,
  required List<WeekPlanRecord> incoming,
  required String currentWeekKey,
  required String incomingWeekKey,
  required int incomingVersion,
  int knownWeekVersion = 0,
}) {
  final ignoredOther =
      local.where((r) => r.weekKey != currentWeekKey).length;
  final localCurrent =
      local.where((r) => r.weekKey == currentWeekKey).toList();

  // A read for a different week is history; it must not change the current
  // week's merged records.
  if (incomingWeekKey != currentWeekKey) {
    return WeekMergeResult(
      mergedRecords: localCurrent,
      currentWeekKey: currentWeekKey,
      acceptedWeekKey: null,
      acceptedVersion: null,
      ignoredOtherWeekRecords: ignoredOther + incoming.length,
      ignoredStaleVersion: false,
      supersededSlotRecords: 0,
      dedupedRecords: 0,
    );
  }

  // Older version lineage is rejected (e.g. a delayed v1 snapshot after the
  // A -> B replacement bumped the week to v2/v4).
  if (incomingVersion < knownWeekVersion) {
    return WeekMergeResult(
      mergedRecords: localCurrent,
      currentWeekKey: currentWeekKey,
      acceptedWeekKey: incomingWeekKey,
      acceptedVersion: incomingVersion,
      ignoredOtherWeekRecords: ignoredOther,
      ignoredStaleVersion: true,
      supersededSlotRecords: 0,
      dedupedRecords: 0,
    );
  }

  final candidates = <WeekPlanRecord>[
    ...localCurrent,
    ...incoming.where((r) => r.weekKey == currentWeekKey),
  ];

  // Highest slot revision per date slot wins for the whole ingredient set.
  final maxRevisionBySlot = <String, int>{};
  for (final r in candidates) {
    final key = '${r.weekKey}|${r.cookingDate}';
    final current = maxRevisionBySlot[key] ?? 0;
    if (r.slotRevision > current) maxRevisionBySlot[key] = r.slotRevision;
  }

  final kept = <WeekPlanRecord>[];
  var superseded = 0;
  for (final r in candidates) {
    final key = '${r.weekKey}|${r.cookingDate}';
    if (r.slotRevision < (maxRevisionBySlot[key] ?? r.slotRevision)) {
      superseded += 1;
    } else {
      kept.add(r);
    }
  }

  // De-duplicate identical rows from repeated authoritative reads.
  final seen = <String>{};
  final merged = <WeekPlanRecord>[];
  var deduped = 0;
  kept.sort((a, b) {
    final byDate = a.cookingDate.compareTo(b.cookingDate);
    if (byDate != 0) return byDate;
    return a.itemId.compareTo(b.itemId);
  });
  for (final r in kept) {
    if (!seen.add(r.dedupeKey)) {
      deduped += 1;
      continue;
    }
    merged.add(r);
  }

  return WeekMergeResult(
    mergedRecords: merged,
    currentWeekKey: currentWeekKey,
    acceptedWeekKey: incomingWeekKey,
    acceptedVersion: incomingVersion,
    ignoredOtherWeekRecords: ignoredOther,
    ignoredStaleVersion: false,
    supersededSlotRecords: superseded,
    dedupedRecords: deduped,
  );
}

/// Legacy buggy merge: union every cached week's records without week
/// scoping.  Retained for regression contrast in tests/tooling.
List<WeekPlanRecord> legacyUnionMerge(List<List<WeekPlanRecord>> recordSets) =>
    recordSets.expand((r) => r).toList();
