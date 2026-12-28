import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/utils/backend_datetime.dart';

void main() {
  group('parseBackendDateTime', () {
    test('interprets naive backend DATETIME values as IST', () {
      expect(
        parseBackendDateTime('2026-06-01 10:00:00'),
        DateTime.utc(2026, 6, 1, 4, 30),
      );
      expect(
        parseBackendDateTime('2026-06-01T10:00:00.250'),
        DateTime.utc(2026, 6, 1, 4, 30, 0, 250),
      );
      expect(
        parseBackendDateTime('2026-01-01 00:15:00'),
        DateTime.utc(2025, 12, 31, 18, 45),
      );
    });

    test('preserves explicit Z and numeric offsets', () {
      expect(
        parseBackendDateTime('2026-06-01T10:00:00Z'),
        DateTime.utc(2026, 6, 1, 10),
      );
      expect(
        parseBackendDateTime('2026-06-01T10:00:00.000Z'),
        DateTime.utc(2026, 6, 1, 10),
      );
      expect(
        parseBackendDateTime('2026-06-01T10:00:00+05:30'),
        DateTime.utc(2026, 6, 1, 4, 30),
      );
      expect(
        parseBackendDateTime('2026-06-01T10:00:00-04:00'),
        DateTime.utc(2026, 6, 1, 14),
      );
    });

    test('returns null for empty or invalid values', () {
      expect(parseBackendDateTime(null), isNull);
      expect(parseBackendDateTime(''), isNull);
      expect(parseBackendDateTime('   '), isNull);
      expect(parseBackendDateTime('not-a-date'), isNull);
    });
  });
}
