import 'dart:io';

import '../../../core/constants/api_endpoints.dart';
import '../../../core/network/api_client.dart';
import '../models/bd_document_model.dart';

/// Talks to the standalone `/bd/documents` API. Nothing here touches the
/// quotation endpoints, so a BD user can never reach quotation data from the
/// mobile app.
class BdDocumentRepository {
  final ApiClient _client = ApiClient();

  Future<List<BdDocumentModel>> getDocuments({
    String? status,
    String? search,
  }) async {
    final params = <String, dynamic>{};
    if (status != null && status.isNotEmpty && status != 'all') {
      params['status'] = status;
    }
    if (search != null && search.isNotEmpty) {
      params['search'] = search;
    }
    final response = await _client.get(
      ApiEndpoints.bdDocuments,
      queryParameters: params,
    );
    if (response is List) {
      return response
          .whereType<Map>()
          .map((e) => BdDocumentModel.fromJson(Map<String, dynamic>.from(e)))
          .toList();
    }
    return [];
  }

  Future<Map<String, dynamic>> getSummary() async {
    final response = await _client.get(ApiEndpoints.bdDocumentSummary);
    return response is Map ? Map<String, dynamic>.from(response) : {};
  }

  /// BD employees an Admin can assign a document to. Admins only.
  Future<List<Map<String, dynamic>>> getAssignableEmployees() async {
    final response = await _client.get(ApiEndpoints.bdDocumentEmployees);
    if (response is List) {
      return response
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    }
    return [];
  }

  Future<BdDocumentModel> getDocumentById(dynamic id) async {
    final response = await _client.get(ApiEndpoints.bdDocumentById(id));
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  Future<BdDocumentModel> createDocument(Map<String, dynamic> payload) async {
    final response = await _client.post(ApiEndpoints.bdDocuments, body: payload);
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  Future<BdDocumentModel> sendForSignature(dynamic id) async {
    final response = await _client.post(ApiEndpoints.bdDocumentSend(id));
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  Future<BdDocumentModel> signDocument(
    dynamic id, {
    String? signatureData,
    String? signedByName,
    String? signedFileUrl,
    String? signedFileName,
  }) async {
    final response = await _client.post(
      ApiEndpoints.bdDocumentSign(id),
      body: {
        'signature_data': ?signatureData,
        'signed_by_name': ?signedByName,
        'signed_file_url': ?signedFileUrl,
        'signed_file_name': ?signedFileName,
      },
    );
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  Future<BdDocumentModel> rejectDocument(dynamic id, String reason) async {
    final response = await _client.post(
      ApiEndpoints.bdDocumentReject(id),
      body: {'reason': reason},
    );
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  /// Uploads the source document or the signed copy (`kind` = source|signed).
  Future<BdDocumentModel> uploadFile({
    required dynamic id,
    required File file,
    required String kind,
  }) async {
    final response = await _client.postMultipart(
      ApiEndpoints.bdDocumentUpload(id),
      file: file,
      field: 'file',
      fields: {'kind': kind},
    );
    return BdDocumentModel.fromJson(Map<String, dynamic>.from(response));
  }

  /// Resolves a stored/signed `/uploads/...` or `/api/media/...` path against
  /// the configured backend so the document opens on the device.
  static String? resolveUrl(String? rawUrl) {
    final raw = (rawUrl ?? '').trim();
    if (raw.isEmpty) return null;
    final uri = Uri.tryParse(raw);
    if (uri == null) return null;
    if (!uri.hasScheme) {
      return '${ApiEndpoints.baseUrl.replaceAll(RegExp(r'/+$'), '')}$raw';
    }
    return raw;
  }
}
