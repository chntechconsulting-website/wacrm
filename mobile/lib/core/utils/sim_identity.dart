/// Helpers for the canonical SIM identity tokens stored on CRM call rows.
///
/// Android subscription ids are carried as `subId:<id>`; devices without a
/// subscription id use `phoneAccount:...` instead.
int? subscriptionIdFromSimAccountId(String? raw) {
  final text = (raw ?? '').trim();
  final lower = text.toLowerCase();
  if (!lower.startsWith('subid:')) return null;
  final parsed = int.tryParse(text.substring(text.indexOf(':') + 1).trim());
  if (parsed == null || parsed < 0) return null;
  return parsed;
}

String? simAccountIdFromSubscriptionId(int? subscriptionId) {
  if (subscriptionId == null || subscriptionId < 0) return null;
  return 'subId:$subscriptionId';
}
