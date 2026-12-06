/// A single, comma separated part of a shopping list item description,
/// e.g. the `2x`, `500g` or `1 bag of milk` in `2x, 500g, 1 bag of milk`.
class _DescriptionPart {
  /// Numeric amount in the part's normalized base unit. A part without an
  /// explicit amount counts as one.
  double amount;

  /// Normalized unit. The empty string is a plain count, `x` an explicit
  /// count (e.g. `2x`).
  String unit;

  /// Output unit, simplified to `kg`/`L` when the normalized amount allows.
  String displayUnit;

  /// Free text following the amount/unit, e.g. `bag of milk`.
  final String text;

  /// Whether an amount was explicitly present in the source description.
  final bool hasAmount;

  /// Whether the count was written with an explicit `x` suffix.
  bool explicitX;

  _DescriptionPart({
    required this.amount,
    this.unit = '',
    this.text = '',
    this.displayUnit = '',
    this.hasAmount = false,
    this.explicitX = false,
  });

  /// Whether two parts describe the same kind of quantity and can be summed.
  bool sameKind(_DescriptionPart other) {
    if (unit != other.unit) return false;
    return text.trim().toLowerCase() == other.text.trim().toLowerCase();
  }

  /// Counts (`x` and bare numbers) are interchangeable while merging.
  bool get _isCount => unit.isEmpty || unit == 'x';

  /// Recomputes the display unit after amounts have been accumulated.
  void _simplifyUnit() {
    displayUnit = _displayUnitFor(amount, unit);
  }

  @override
  String toString() {
    var shownAmount = amount;
    var outUnit = displayUnit.isNotEmpty ? displayUnit : unit;
    if (outUnit == 'kg' && unit == 'g') {
      shownAmount = amount / 1000;
    } else if (outUnit == 'L' && unit == 'ml') {
      shownAmount = amount / 1000;
    }
    final rounded = (shownAmount * 100000).roundToDouble() / 100000;
    final number = rounded == rounded.roundToDouble()
        ? rounded.toInt().toString()
        : rounded
            .toStringAsFixed(5)
            .replaceFirst(RegExp(r'0+$'), '')
            .replaceFirst(RegExp(r'\.$'), '');
    if (unit == 'x' && text.isEmpty && explicitX) return '${number}x';
    if (outUnit.isNotEmpty) {
      final separator = (unit == 'g' || unit == 'mg') && text.isNotEmpty
          ? ' '
          : '';
      return '$number$separator$outUnit${text.isEmpty ? '' : ' $text'}';
    }
    // Plain text without any unit: a single item is rendered without the
    // leading `1`, larger amounts keep their number (e.g. `2 Gouda`).
    if (text.isNotEmpty) {
      if (amount == 1 && !hasAmount) return text;
      return '$number $text';
    }
    return text.isEmpty ? number : '$number $text';
  }
}

/// Pure-Dart, dependency-free counterpart of the backend `description_merger`.
///
/// It combines two descriptions of the same shopping list item in an
/// *additive* way: `2x` plus `3x` becomes `5x`, `500g` plus `1kg` becomes
/// `1500g`, instead of one description silently overwriting the other.
abstract class OfflineDescriptionMerger {
  static final RegExp _fractionUnicode = RegExp(
    r'[¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞]',
  );

  static const Map<String, String> _unicodeFractions = {
    '¼': '0.25',
    '½': '0.5',
    '¾': '0.75',
    '⅐': '0.142857142857',
    '⅑': '0.111111111111',
    '⅒': '0.1',
    '⅓': '0.333333333333',
    '⅔': '0.666666666667',
    '⅕': '0.2',
    '⅖': '0.4',
    '⅗': '0.6',
    '⅘': '0.8',
    '⅙': '0.166666666667',
    '⅚': '0.833333333333',
    '⅛': '0.125',
    '⅜': '0.375',
    '⅝': '0.625',
    '⅞': '0.875',
  };

  static final RegExp _leadingAmount =
      RegExp(r'^\s*([0-9]+(?:[.,][0-9]+)?)\s*');
  static final RegExp _unit =
      RegExp(r'^(x|mg|g|kg|ml|l)\b', caseSensitive: false);

  /// Merges [description] with an [added] description, accumulating amounts.
  ///
  /// Empty descriptions count as one explicit unit (`1x`), matching the
  /// backend, so adding an item without a quantity still raises its count.
  static String merge(String description, String added) {
    final base = _parse(description.isEmpty ? '1x' : description);
    final additions = _parse(added.isEmpty ? '1x' : added);

    for (final addition in additions) {
      final targetIndex =
          base.indexWhere((part) => _sameKind(part, addition));
      if (targetIndex < 0) {
        base.add(addition);
      } else {
        // Detect duplicates in the base description before accumulating, so
        // `1, 1, 2` plus `1` coalesces to `5` while distinct counts such as
        // `1, 2` plus `1` stay as `2, 2`.
        final originalTargetAmount = base[targetIndex].amount;
        final hasDuplicateBaseCount = base
            .where((part) =>
                part._isCount &&
                part.text.isEmpty &&
                part.amount == originalTargetAmount &&
                !identical(part, base[targetIndex]))
            .isNotEmpty;
        final target = base[targetIndex]..amount += addition.amount;
        if (target._isCount &&
            addition._isCount &&
            target.text.isEmpty &&
            addition.text.isEmpty) {
          var i = targetIndex + 1;
          if (!hasDuplicateBaseCount) continue;
          while (i < base.length) {
            final other = base[i];
            if (_sameKind(other, target) && other.text.isEmpty) {
              target.amount += other.amount;
              base.removeAt(i);
            } else {
              i++;
            }
          }
        } else if (target.unit.isNotEmpty) {
          target._simplifyUnit();
        }
      }
    }

    return base.map((part) => part.toString()).join(', ');
  }

  static bool _sameKind(_DescriptionPart a, _DescriptionPart b) {
    if (a._isCount || b._isCount) {
      if (a._isCount && b._isCount) {
        return a.text.trim().toLowerCase() == b.text.trim().toLowerCase();
      }
      return false;
    }
    return a.sameKind(b);
  }

  static List<_DescriptionPart> _parse(String input) {
    final cleaned = _clean(input);
    final parts = <_DescriptionPart>[];
    for (final rawPart in cleaned.split(',')) {
      final part = rawPart.trim();
      if (part.isNotEmpty) parts.add(_parsePart(part));
    }

    return parts;
  }

  static _DescriptionPart _parsePart(String part) {
    var amount = 1.0;
    var hasAmount = false;
    var rest = part;
    final amountMatch = _leadingAmount.firstMatch(part);
    if (amountMatch != null) {
      amount = double.parse(amountMatch.group(1)!.replaceAll(',', '.'));
      hasAmount = true;
      rest = part.substring(amountMatch.end);
    }

    var unit = '';
    var explicitX = false;
    final unitMatch = _unit.firstMatch(rest);
    if (unitMatch != null) {
      unit = unitMatch.group(1)!.toLowerCase();
      rest = rest.substring(unitMatch.end);
      if (unit == 'x') explicitX = true;
    }
    switch (unit) {
      case 'kg':
        unit = 'g';
        amount *= 1000;
      case 'l':
        unit = 'ml';
        amount *= 1000;
    }

    return _DescriptionPart(
      amount: amount,
      unit: unit,
      text: rest.trim(),
      displayUnit: _displayUnitFor(amount, unit),
      hasAmount: hasAmount,
      explicitX: explicitX,
    );
  }

  static String _displayUnitFor(
    double normalizedAmount,
    String normalizedUnit,
  ) {
    if (normalizedUnit == 'g' && normalizedAmount % 1000 == 0) return 'kg';
    if (normalizedUnit == 'ml' && normalizedAmount % 1000 == 0) return 'L';
    return normalizedUnit;
  }

  static String _clean(String input) {
    var result = input.replaceAllMapped(
      _fractionUnicode,
      (match) => _unicodeFractions[match.group(0)] ?? match.group(0)!,
    );
    // `1/2` -> `0.5`
    result = result.replaceAllMapped(
      RegExp(r'(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)'),
      (match) => (double.parse(match.group(1)!) /
              double.parse(match.group(2)!))
          .toString(),
    );
    // `2,5ml` -> `2.5ml`, but keep thousands separators untouched.
    result = result.replaceAllMapped(
      RegExp(r'(\d+),(\d{1,2})(?!\d)'),
      (match) => '${match.group(1)}.${match.group(2)}',
    );

    return result;
  }
}
