import '../../../core/constants/api_endpoints.dart';
import '../../../core/network/api_client.dart';
import '../models/lead_assignment_popup_model.dart';
import '../models/notification_model.dart';

class NotificationsRepository {
  final ApiClient _client = ApiClient();

  Future<List<NotificationModel>> getNotifications() async {
    final response = await _client.get(ApiEndpoints.notifications);
    if (response is List) {
      return response.map((json) => NotificationModel.fromJson(json)).toList();
    }
    return [];
  }

  Future<void> markAsRead(int id) async {
    await _client.put(ApiEndpoints.markNotificationRead(id));
  }

  Future<void> markAllAsRead() async {
    await _client.post(ApiEndpoints.markAllNotificationsRead);
  }

  Future<void> clearAll() async {
    await _client.delete(ApiEndpoints.clearAllNotifications);
  }

  /// Claims the oldest undelivered lead-assignment popup for the signed-in
  /// user. Returns null when the queue is empty; the backend marks the row as
  /// delivered before returning it, so the same popup cannot appear twice.
  Future<LeadAssignmentPopupModel?> claimNextLeadAssignmentPopup() async {
    final response = await _client.post(
      ApiEndpoints.claimNextLeadAssignmentPopup,
    );
    if (response is Map<String, dynamic>) {
      return LeadAssignmentPopupModel.fromJson(response);
    }
    if (response is Map) {
      return LeadAssignmentPopupModel.fromJson(
        Map<String, dynamic>.from(response),
      );
    }
    return null;
  }
}
