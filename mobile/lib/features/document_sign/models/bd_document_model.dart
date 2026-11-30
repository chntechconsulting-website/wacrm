/// Business Development Document Sign models.
///
/// This is a standalone entity backed by the `/bd/documents` API. It never
/// shares a table, a model, or an endpoint with the quotation workflow.
class BdDocumentEventModel {
  final int id;
  final String action;
  final String? fromStatus;
  final String? toStatus;
  final String? actorName;
  final String? note;
  final String? createdAt;

  BdDocumentEventModel({
    required this.id,
    required this.action,
    this.fromStatus,
    this.toStatus,
    this.actorName,
    this.note,
    this.createdAt,
  });

  factory BdDocumentEventModel.fromJson(Map<String, dynamic> json) {
    return BdDocumentEventModel(
      id: json['id'] ?? 0,
      action: (json['action'] ?? '').toString(),
      fromStatus: json['from_status']?.toString(),
      toStatus: json['to_status']?.toString(),
      actorName: json['actor_name']?.toString(),
      note: json['note']?.toString(),
      createdAt: json['created_at']?.toString(),
    );
  }
}

class BdDocumentModel {
  final int id;
  final String title;
  final String? documentType;
  final String? customerName;
  final String? companyName;
  final String? phone;
  final String? email;
  final String? notes;
  final String status;
  final String statusLabel;
  final String? sourceFileUrl;
  final String? sourceFileName;
  final String? signedFileUrl;
  final String? signedFileName;
  final bool hasSignature;
  final String? signedByName;
  final String? rejectionReason;
  final int? assignedEmployeeId;
  final int? assignedUserId;
  final String? assignedToName;
  final String? sentAt;
  final String? signedAt;
  final String? rejectedAt;
  final String? createdAt;
  final String? updatedAt;
  final List<BdDocumentEventModel> history;

  BdDocumentModel({
    required this.id,
    required this.title,
    this.documentType,
    this.customerName,
    this.companyName,
    this.phone,
    this.email,
    this.notes,
    required this.status,
    required this.statusLabel,
    this.sourceFileUrl,
    this.sourceFileName,
    this.signedFileUrl,
    this.signedFileName,
    this.hasSignature = false,
    this.signedByName,
    this.rejectionReason,
    this.assignedEmployeeId,
    this.assignedUserId,
    this.assignedToName,
    this.sentAt,
    this.signedAt,
    this.rejectedAt,
    this.createdAt,
    this.updatedAt,
    this.history = const [],
  });

  bool get isSigned => status == 'SIGNED';
  bool get isRejected => status == 'REJECTED';

  factory BdDocumentModel.fromJson(Map<String, dynamic> json) {
    final rawHistory = json['history'];
    return BdDocumentModel(
      id: json['id'] ?? 0,
      title: (json['title'] ?? 'Untitled document').toString(),
      documentType: json['document_type']?.toString(),
      customerName: json['customer_name']?.toString(),
      companyName: json['company_name']?.toString(),
      phone: json['phone']?.toString(),
      email: json['email']?.toString(),
      notes: json['notes']?.toString(),
      status: (json['status'] ?? 'PENDING').toString().toUpperCase(),
      statusLabel: (json['status_label'] ?? json['status'] ?? 'Pending')
          .toString(),
      sourceFileUrl: json['source_file_url']?.toString(),
      sourceFileName: json['source_file_name']?.toString(),
      signedFileUrl: json['signed_file_url']?.toString(),
      signedFileName: json['signed_file_name']?.toString(),
      hasSignature: json['has_signature'] == true,
      signedByName: json['signed_by_name']?.toString(),
      rejectionReason: json['rejection_reason']?.toString(),
      assignedEmployeeId: json['assigned_employee_id'],
      assignedUserId: json['assigned_user_id'],
      assignedToName: json['assigned_to_name']?.toString(),
      sentAt: json['sent_at']?.toString(),
      signedAt: json['signed_at']?.toString(),
      rejectedAt: json['rejected_at']?.toString(),
      createdAt: json['created_at']?.toString(),
      updatedAt: json['updated_at']?.toString(),
      history: rawHistory is List
          ? rawHistory
              .whereType<Map>()
              .map((e) => BdDocumentEventModel.fromJson(
                    Map<String, dynamic>.from(e),
                  ))
              .toList()
          : const [],
    );
  }
}
