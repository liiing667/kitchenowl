import 'package:flutter_test/flutter_test.dart';
import 'package:kitchenowl/helpers/offline_description_merger.dart';

void main() {
  group('OfflineDescriptionMerger additive quantities', () {
    test('two plain additions become two units', () {
      expect(OfflineDescriptionMerger.merge('', ''), '2x');
    });

    test('explicit counts are added up', () {
      expect(OfflineDescriptionMerger.merge('2x', '3x'), '5x');
      expect(OfflineDescriptionMerger.merge('2', '3'), '5');
    });

    test('an empty new description still adds one unit', () {
      expect(OfflineDescriptionMerger.merge('3x', ''), '4x');
    });

    test('comma decimals are supported', () {
      expect(OfflineDescriptionMerger.merge('2,5ml', '1,5ml'), '4ml');
    });

    test('weights in different units are accumulated', () {
      expect(OfflineDescriptionMerger.merge('500g', '1kg'), '1500g');
    });

    test('volumes in different units are accumulated', () {
      expect(OfflineDescriptionMerger.merge('1l', '10ml'), '1010ml');
    });

    test('matching free text is accumulated', () {
      expect(
        OfflineDescriptionMerger.merge('1 bag of milk', '1 bag of milk'),
        '2 bag of milk',
      );
    });

    test('different free text is kept as separate parts', () {
      expect(
        OfflineDescriptionMerger.merge('Gouda', 'Emmentaler'),
        'Gouda, Emmentaler',
      );
    });

    test('unicode fractions are interpreted', () {
      expect(OfflineDescriptionMerger.merge('½', '½'), '1');
    });

    test('multiple parts each accumulate independently', () {
      expect(
        OfflineDescriptionMerger.merge('300ml, 1x', '2'),
        '300ml, 3x',
      );
    });

    test('the supermarket scenario: Milk plus Milk 2x', () {
      expect(OfflineDescriptionMerger.merge('', '2x'), '3x');
    });
  });
}
