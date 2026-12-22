/// Parsing helpers for timestamps returned by the CRM backend.
///
/// MySQL DATETIME values come back without a timezone suffix and represent
/// Indian Standard Time (UTC+05:30). `DateTime.tryParse` alone would treat
/// those as device-local time, shifting matching windows for employees outside
/// IST. Explicit `Z` or numeric offsets are preserved and normalized to UTC.
library;

const Duration _istOffset = Duration(hours: 5, minutes: 30);

final RegExp _hasTimePattern = RegExp(r'[T ]\d{2}:\d{2}');
final RegExp _explicitZonePattern = RegExp(r'(?:[zZ]|[+-]\d{2}(?::?\d{2})?)$');

/// Parses a backend timestamp as an absolute UTC [DateTime].
///
/// Naive values (no `Z`/offset) are interpreted as IST wall time. Values with
/// an explicit timezone are parsed by their stated offset. Returns null when
/// [raw] is empty or cannot be parsed.
DateTime? parseBackendDateTime(Object? raw) {
  final text = (raw ?? '').toString().trim();
  if (text.isEmpty) return null;
  final parsed = DateTime.tryParse(text);
  if (parsed == null) return null;
  final hasTime = _hasTimePattern.hasMatch(text);
  if (hasTime && _explicitZonePattern.hasMatch(text)) {
    return parsed.toUtc();
  }
  // `parsed` carries the naive wall-clock fields. Rebuild them explicitly in
  // UTC and subtract the IST offset, so the device timezone is never involved.
  final wall = DateTime.utc(
    parsed.year,
    parsed.month,
    parsed.day,
    parsed.hour,
    parsed.minute,
    parsed.second,
    parsed.millisecond,
    parsed.microsecond,
  );
  return wall.subtract(_istOffset);
}
