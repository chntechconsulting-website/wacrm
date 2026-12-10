class LeadAssignmentPopupModel {
  final int notificationId;
  final int? leadId;
  final String title;
  final String message;
  final String leadName;
  final String companyName;
  final String phoneNumber;
  final String leadSource;
  final String assignedBy;
  final String? assignedAt;
  final String? linkUrl;
  final bool isBulk;

  LeadAssignmentPopupModel({
    required this.notificationId,
    this.leadId,
    required this.title,
    required this.message,
    required this.leadName,
    required this.companyName,
    required this.phoneNumber,
    required this.leadSource,
    required this.assignedBy,
    this.assignedAt,
    this.linkUrl,
    this.isBulk = false,
  });

  factory LeadAssignmentPopupModel.fromJson(Map<String, dynamic> json) {
    return LeadAssignmentPopupModel(
      notificationId: _asInt(json['notification_id']) ?? 0,
      leadId: _asInt(json['lead_id']),
      title: (json['title'] as String?)?.trim().isNotEmpty == true
          ? json['title'] as String
          : 'New Lead Assigned!',
      message: json['message'] as String? ?? '',
      leadName: json['lead_name'] as String? ?? '',
      companyName: json['company_name'] as String? ?? '',
      phoneNumber: json['phone_number'] as String? ?? '',
      leadSource: json['lead_source'] as String? ?? '',
      assignedBy: json['assigned_by'] as String? ?? '',
      assignedAt: json['assigned_at'] as String?,
      linkUrl: json['link_url'] as String?,
      isBulk: json['is_bulk'] == true,
    );
  }

  static int? _asInt(dynamic value) {
    if (value is int) return value;
    if (value is num) return value.toInt();
    if (value is String) return int.tryParse(value);
    return null;
  }
}
