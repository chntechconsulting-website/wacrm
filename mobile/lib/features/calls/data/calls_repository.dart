import '../../../core/constants/api_endpoints.dart';
import '../../../core/network/api_client.dart';
import '../../../core/network/api_exceptions.dart';
import '../models/call_log_model.dart';

class CallsRepository {
  final ApiClient _client = ApiClient();

  Future<List<CallLogModel>> getCalls({
    int page = 1,
    int pageSize = 20,
    int? leadId,
  }) async {
    final response = await _client.get(
      ApiEndpoints.ivrCalls,
      queryParameters: {
        'page': page,
        // The current backend paginates with `limit`; `page_size`/`per_page`
        // are kept for older deployments but were silently ignored, so the
        // app displayed 50 rows instead of the requested 20.
        'limit': pageSize,
        'page_size': pageSize,
        'per_page': pageSize,
        if (leadId != null) 'lead_id': leadId,
      },
    );

    if (response is Map && response.containsKey('calls')) {
      final list = response['calls'] as List;
      return list.map((json) => CallLogModel.fromJson(json)).toList();
    } else if (response is Map && response.containsKey('items')) {
      final list = response['items'] as List;
      return list.map((json) => CallLogModel.fromJson(json)).toList();
    } else if (response is List) {
      return response.map((json) => CallLogModel.fromJson(json)).toList();
    }
    return [];
  }

  Future<Map<String, dynamic>> getAgentExtension() async {
    try {
      final response = await _client.get(ApiEndpoints.dooctiAgentExtension);
      if (response is Map<String, dynamic>) {
        return response;
      }
      return {'registered': false};
    } catch (_) {
      return {'registered': false};
    }
  }

  Future<Map<String, dynamic>> initiateDooctiCall({
    required String phone,
    int? leadId,
    String? notes,
    int? customerPocId,
  }) async {
    final body = {
      'phone_number': phone,
      'phone': phone,
      'customer_phone': phone,
      if (leadId != null) 'lead_id': leadId,
      if (notes != null) 'notes': notes,
      if (customerPocId != null) 'customer_poc_id': customerPocId,
    };
    final response = await _client.post(ApiEndpoints.dooctiCall, body: body);
    if (response is Map<String, dynamic>) {
      return response;
    }
    return {'status': 'success', 'data': response};
  }

  /// Updates the call-log row that was already created by the DooCTI
  /// click-to-call request. Ending a DooCTI call must never insert a second
  /// manual-call row, otherwise one physical call appears twice in Call Logs.
  Future<Map<String, dynamic>?> updateCallStatus({
    required int callId,
    required String callStatus,
    required int durationSeconds,
    String? notes,
  }) async {
    final response = await _client.post(
      ApiEndpoints.ivrCallUpdateStatus(callId),
      body: {
        'call_status': callStatus,
        'duration_seconds': durationSeconds,
        if (notes != null && notes.trim().isNotEmpty) 'notes': notes.trim(),
      },
    );
    return response is Map<String, dynamic> ? response : null;
  }

  Future<void> initiateIvrCall({
    required String phone,
    int? leadId,
    String? notes,
  }) async {
    final body = {
      'phone': phone,
      'customer_phone': phone,
      'phone_number': phone,
      if (leadId != null) 'lead_id': leadId,
      if (notes != null) 'notes': notes,
    };
    await _client.post(ApiEndpoints.initiateCall, body: body);
  }

  Future<Map<String, dynamic>?> logManualCall({
    String? customerNumber,
    String? customerPhone,
    required String callStatus,
    required int durationSeconds,
    int? leadId,
    String? notes,
    String? clientCallId,
    String? callDirection,
    String? startedAt,
    String? answeredAt,
    String? endedAt,
    String? recordingUrl,
    String? simAccountId,
    int? simSubscriptionId,
    String? simLabel,
    int? simSlot,
    String? simPhoneNumber,
    String? callSource,
    String? nativeCallReference,
    String? syncOrigin,
    int? nativeCallDateMs,
    int? nativeCallId,
    int? customerPocId,
  }) async {
    final effectivePhone = customerPhone ?? customerNumber ?? '';
    final body = {
      'customer_phone': effectivePhone,
      'customer_number': effectivePhone,
      'call_status': callStatus,
      'duration_seconds': durationSeconds,
      if (leadId != null) 'lead_id': leadId,
      if (customerPocId != null) 'customer_poc_id': customerPocId,
      if (notes != null) 'notes': notes,
      if (clientCallId != null) 'client_call_id': clientCallId,
      if (callDirection != null) 'call_direction': callDirection,
      if (startedAt != null) 'started_at': startedAt,
      if (answeredAt != null) 'answered_at': answeredAt,
      if (endedAt != null) 'ended_at': endedAt,
      if (recordingUrl != null) 'recording_url': recordingUrl,
      if (simAccountId != null) 'sim_account_id': simAccountId,
      if (simSubscriptionId != null) 'sim_subscription_id': simSubscriptionId,
      if (simLabel != null) 'sim_label': simLabel,
      if (simSlot != null) 'sim_slot': simSlot,
      if (simPhoneNumber != null) 'sim_phone_number': simPhoneNumber,
      if (callSource != null) 'call_source': callSource,
      if (nativeCallReference != null)
        'native_call_reference': nativeCallReference,
      if (syncOrigin != null) 'sync_origin': syncOrigin,
      if (nativeCallDateMs != null) 'native_call_date_ms': nativeCallDateMs,
      if (nativeCallId != null) 'native_call_id': nativeCallId,
    };

    try {
      final response = await _client.post(ApiEndpoints.manualCall, body: body);
      return response is Map<String, dynamic> ? response : null;
    } on ApiException catch (e) {
      if (e.statusCode == 404 || e.statusCode == 405) {
        final response = await _client.post(
          ApiEndpoints.manualCallLegacy,
          body: body,
        );
        return response is Map<String, dynamic> ? response : null;
      }
      rethrow;
    }
  }
}
