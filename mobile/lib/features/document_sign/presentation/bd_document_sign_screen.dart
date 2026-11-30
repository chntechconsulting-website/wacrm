import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../../core/constants/app_colors.dart';
import '../../../core/network/api_exceptions.dart';
import '../../../core/widgets/empty_state.dart';
import '../../../core/widgets/error_view.dart';
import '../../../core/widgets/loading_indicator.dart';
import '../../../core/widgets/pingo_mascot_widget.dart';
import '../../../core/widgets/wacrm_badge.dart';
import '../../../core/widgets/wacrm_button.dart';
import '../../../core/widgets/wacrm_card.dart';
import '../../auth/models/user_model.dart';
import '../../auth/providers/auth_provider.dart';
import '../data/bd_document_repository.dart';
import '../models/bd_document_model.dart';

/// Business Development Document Sign workspace.
///
/// This screen is a standalone module: it reads and writes only the
/// `/bd/documents` API and never touches the quotation workflow. Quotations
/// are hidden from BD users everywhere, so a BD employee sees only this
/// workspace on mobile.
class BdDocumentSignScreen extends StatefulWidget {
  const BdDocumentSignScreen({super.key});

  @override
  State<BdDocumentSignScreen> createState() => _BdDocumentSignScreenState();
}

class _BdDocumentSignScreenState extends State<BdDocumentSignScreen> {
  final BdDocumentRepository _repository = BdDocumentRepository();

  List<BdDocumentModel> _documents = const [];
  Map<String, dynamic> _summary = const {};
  String _statusFilter = 'all';
  bool _isLoading = true;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  UserModel? get _user => context.read<AuthProvider>().currentUser;

  bool get _isDocumentAdmin {
    final user = _user;
    return user?.isAdmin == true || user?.bdSpecialAdmin == true;
  }

  Future<void> _load({bool showLoading = true}) async {
    if (showLoading) setState(() => _isLoading = true);
    try {
      final results = await Future.wait([
        _repository.getDocuments(status: _statusFilter),
        _repository.getSummary(),
      ]);
      if (!mounted) return;
      setState(() {
        _documents = results[0] as List<BdDocumentModel>;
        _summary = results[1] as Map<String, dynamic>;
        _errorMessage = null;
        _isLoading = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _errorMessage = e.message;
        _isLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Failed to load documents: $e';
        _isLoading = false;
      });
    }
  }

  void _setFilter(String value) {
    if (_statusFilter == value) return;
    setState(() => _statusFilter = value);
    _load(showLoading: false);
  }

  Future<void> _openDetail(BdDocumentModel document) async {
    await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (_) => _BdDocumentDetailScreen(documentId: document.id),
      ),
    );
    if (mounted) _load(showLoading: false);
  }

  Future<void> _assignDocument() async {
    final created = await showDialog<bool>(
      context: context,
      builder: (_) => const _AssignDocumentDialog(),
    );
    if (created == true && mounted) _load(showLoading: false);
  }

  @override
  Widget build(BuildContext context) {
    final user = context.watch<AuthProvider>().currentUser;
    final canAccess = user?.canAccessDocumentSign == true;

    if (!canAccess) {
      return Scaffold(
        backgroundColor: AppColors.background,
        appBar: AppBar(title: const Text('Document Sign')),
        body: const EmptyState(
          title: 'Access Restricted',
          subtitle:
              'Document Sign is only available to Business Development and Administrators.',
          pingoPose: PingoPoses.idea,
        ),
      );
    }

    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: const Text('Document Sign'),
        actions: [
          if (_isDocumentAdmin)
            IconButton(
              tooltip: 'Assign document',
              icon: const Icon(Icons.assignment_add),
              onPressed: _assignDocument,
            ),
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: () => _load(),
          ),
        ],
      ),
      body: Column(
        children: [
          _buildSummary(),
          _buildFilters(),
          Expanded(child: _buildList()),
        ],
      ),
    );
  }

  Widget _buildSummary() {
    int count(String key) => (_summary[key] as num?)?.toInt() ?? 0;
    return Container(
      color: AppColors.card,
      padding: const EdgeInsets.fromLTRB(12, 12, 12, 8),
      child: Row(
        children: [
          _kpi('Total', count('total'), AppColors.accent),
          _kpi('Pending', count('pending'), const Color(0xFFD97706)),
          _kpi('Sent', count('sent'), const Color(0xFF2563EB)),
          _kpi('Signed', count('signed'), const Color(0xFF059669)),
          _kpi('Rejected', count('rejected'), AppColors.danger),
        ],
      ),
    );
  }

  Widget _kpi(String label, int value, Color color) {
    return Expanded(
      child: Container(
        margin: const EdgeInsets.symmetric(horizontal: 3),
        padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 6),
        decoration: BoxDecoration(
          color: color.withValues(alpha: 0.08),
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: color.withValues(alpha: 0.18)),
        ),
        child: Column(
          children: [
            Text(
              '$value',
              style: TextStyle(
                fontSize: 18,
                fontWeight: FontWeight.w800,
                color: color,
              ),
            ),
            const SizedBox(height: 2),
            Text(
              label,
              style: const TextStyle(fontSize: 10, color: AppColors.textMuted),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildFilters() {
    const filters = {
      'all': 'All',
      'PENDING': 'Pending',
      'SENT': 'Sent',
      'SIGNED': 'Signed',
      'REJECTED': 'Rejected',
    };
    return Container(
      color: AppColors.card,
      padding: const EdgeInsets.fromLTRB(12, 0, 12, 10),
      child: SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Row(
          children: filters.entries
              .map(
                (entry) => Padding(
                  padding: const EdgeInsets.only(right: 8),
                  child: ChoiceChip(
                    label: Text(
                      entry.value,
                      style: TextStyle(
                        fontSize: 12,
                        fontWeight: _statusFilter == entry.key
                            ? FontWeight.w700
                            : FontWeight.w500,
                        color: _statusFilter == entry.key
                            ? AppColors.white
                            : AppColors.textMain,
                      ),
                    ),
                    selected: _statusFilter == entry.key,
                    selectedColor: AppColors.primary,
                    backgroundColor: AppColors.cardHover,
                    side: BorderSide(
                      color: _statusFilter == entry.key
                          ? AppColors.primary
                          : AppColors.border,
                    ),
                    onSelected: (_) => _setFilter(entry.key),
                    showCheckmark: false,
                  ),
                ),
              )
              .toList(),
        ),
      ),
    );
  }

  Widget _buildList() {
    if (_isLoading && _documents.isEmpty) {
      return const LoadingIndicator(message: 'Loading documents...');
    }
    if (_errorMessage != null && _documents.isEmpty) {
      return ErrorView(message: _errorMessage!, onRetry: () => _load());
    }
    if (_documents.isEmpty) {
      return const EmptyState(
        title: 'No Documents',
        subtitle:
            'Documents assigned to you for signing will appear here.',
        pingoPose: PingoPoses.inspect,
      );
    }
    return RefreshIndicator(
      color: AppColors.primary,
      onRefresh: () => _load(showLoading: false),
      child: ListView.separated(
        padding: const EdgeInsets.all(16),
        itemCount: _documents.length,
        separatorBuilder: (_, _) => const SizedBox(height: 12),
        itemBuilder: (context, index) {
          final doc = _documents[index];
          return WacrmCard(
            onTap: () => _openDetail(doc),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            doc.title,
                            style: const TextStyle(
                              fontSize: 15,
                              fontWeight: FontWeight.w700,
                              color: AppColors.textMain,
                            ),
                          ),
                          if ((doc.customerName ?? '').isNotEmpty) ...[
                            const SizedBox(height: 2),
                            Text(
                              doc.companyName?.isNotEmpty == true
                                  ? '${doc.customerName} • ${doc.companyName}'
                                  : doc.customerName!,
                              style: const TextStyle(
                                fontSize: 12,
                                color: AppColors.textMuted,
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                    WacrmBadge.status(doc.status),
                  ],
                ),
                if ((doc.documentType ?? '').isNotEmpty) ...[
                  const SizedBox(height: 6),
                  Text(
                    doc.documentType!,
                    style: const TextStyle(
                      fontSize: 11,
                      color: AppColors.textLight,
                    ),
                  ),
                ],
                const Divider(height: 22),
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Expanded(
                      child: Text(
                        doc.assignedToName != null
                            ? 'Assigned to ${doc.assignedToName}'
                            : 'Owner ${doc.assignedEmployeeId ?? '—'}',
                        style: const TextStyle(
                          fontSize: 12,
                          color: AppColors.textMuted,
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text(
                      _formatWhen(doc.signedAt ?? doc.sentAt ?? doc.createdAt),
                      style: const TextStyle(
                        fontSize: 11,
                        color: AppColors.textLight,
                      ),
                    ),
                  ],
                ),
              ],
            ),
          );
        },
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Detail
// ---------------------------------------------------------------------------
class _BdDocumentDetailScreen extends StatefulWidget {
  const _BdDocumentDetailScreen({required this.documentId});

  final int documentId;

  @override
  State<_BdDocumentDetailScreen> createState() =>
      _BdDocumentDetailScreenState();
}

class _BdDocumentDetailScreenState extends State<_BdDocumentDetailScreen> {
  final BdDocumentRepository _repository = BdDocumentRepository();

  BdDocumentModel? _document;
  bool _isLoading = true;
  String? _errorMessage;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  UserModel? get _user => context.read<AuthProvider>().currentUser;

  bool get _isAdmin {
    final user = _user;
    return user?.isAdmin == true || user?.bdSpecialAdmin == true;
  }

  bool get _canAct {
    final user = _user;
    final doc = _document;
    if (doc == null || user == null) return false;
    return _isAdmin || doc.assignedUserId == user.id;
  }

  Future<void> _load() async {
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });
    try {
      final doc = await _repository.getDocumentById(widget.documentId);
      if (!mounted) return;
      setState(() {
        _document = doc;
        _isLoading = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _errorMessage = e.message;
        _isLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Failed to load document: $e';
        _isLoading = false;
      });
    }
  }

  void _toast(String message, {bool error = false}) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(message),
        backgroundColor: error ? AppColors.danger : AppColors.success,
      ),
    );
  }

  Future<void> _run(Future<void> Function() action) async {
    setState(() => _busy = true);
    try {
      await action();
    } on ApiException catch (e) {
      _toast(e.message, error: true);
    } catch (e) {
      _toast('$e', error: true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _sendForSignature() => _run(() async {
        await _repository.sendForSignature(widget.documentId);
        await _load();
        _toast('Document sent for signature.');
      });

  Future<void> _sign() async {
    final result = await showModalBottomSheet<_SignatureResult>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppColors.card,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(18)),
      ),
      builder: (_) => _SignatureCaptureSheet(
        suggestedName: _document?.customerName ?? '',
      ),
    );
    if (result == null) return;
    await _run(() async {
      await _repository.signDocument(
        widget.documentId,
        signatureData: result.signatureData,
        signedByName: result.signedByName,
      );
      await _load();
      _toast('Document signed successfully.');
    });
  }

  Future<void> _reject() async {
    final reason = await showDialog<String>(
      context: context,
      builder: (_) => const _RejectReasonDialog(),
    );
    if (reason == null) return;
    await _run(() async {
      await _repository.rejectDocument(widget.documentId, reason);
      await _load();
      _toast('Document rejected.');
    });
  }

  Future<void> _upload(String kind) async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      builder: (_) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(Icons.photo_camera_rounded),
              title: const Text('Take a photo'),
              onTap: () => Navigator.pop(context, ImageSource.camera),
            ),
            ListTile(
              leading: const Icon(Icons.photo_library_rounded),
              title: const Text('Choose from gallery'),
              onTap: () => Navigator.pop(context, ImageSource.gallery),
            ),
          ],
        ),
      ),
    );
    if (source == null) return;

    final picked = await ImagePicker().pickImage(
      source: source,
      imageQuality: 85,
      maxWidth: 2400,
    );
    if (picked == null) return;
    final file = File(picked.path);
    if (await file.length() == 0) {
      _toast('The selected file is empty.', error: true);
      return;
    }
    await _run(() async {
      await _repository.uploadFile(
        id: widget.documentId,
        file: file,
        kind: kind,
      );
      await _load();
      _toast(kind == 'signed'
          ? 'Signed document uploaded.'
          : 'Source document uploaded.');
    });
  }

  Future<void> _openFile(String? url) async {
    final resolved = BdDocumentRepository.resolveUrl(url);
    if (resolved == null) {
      _toast('No file attached.', error: true);
      return;
    }
    final uri = Uri.tryParse(resolved);
    if (uri == null || !await canLaunchUrl(uri)) {
      _toast('Could not open the document.', error: true);
      return;
    }
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: Text(_document?.title ?? 'Document Sign'),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: _load,
          ),
        ],
      ),
      body: _isLoading
          ? const LoadingIndicator(message: 'Loading document...')
          : _errorMessage != null
              ? ErrorView(message: _errorMessage!, onRetry: _load)
              : _buildBody(),
    );
  }

  Widget _buildBody() {
    final doc = _document!;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        WacrmCard(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(
                      doc.title,
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w800,
                        color: AppColors.textMain,
                      ),
                    ),
                  ),
                  WacrmBadge.status(doc.status),
                ],
              ),
              if ((doc.documentType ?? '').isNotEmpty) ...[
                const SizedBox(height: 4),
                Text(
                  doc.documentType!,
                  style: const TextStyle(
                    fontSize: 12,
                    color: AppColors.textMuted,
                  ),
                ),
              ],
              const Divider(height: 24),
              _infoRow('Customer', doc.customerName),
              _infoRow('Company', doc.companyName),
              _infoRow('Phone', doc.phone),
              _infoRow('Email', doc.email),
              _infoRow('Assigned To', doc.assignedToName),
              _infoRow('Signed By', doc.signedByName),
              _infoRow('Sent', _formatWhen(doc.sentAt)),
              _infoRow('Signed', _formatWhen(doc.signedAt)),
              if (doc.isRejected) _infoRow('Rejected', _formatWhen(doc.rejectedAt)),
              if ((doc.rejectionReason ?? '').isNotEmpty)
                _infoRow('Rejection Reason', doc.rejectionReason),
              if ((doc.notes ?? '').isNotEmpty) _infoRow('Notes', doc.notes),
            ],
          ),
        ),
        const SizedBox(height: 16),
        WacrmCard(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Documents',
                style: TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                  color: AppColors.textMain,
                ),
              ),
              const SizedBox(height: 12),
              _fileRow(
                label: 'Source Document',
                name: doc.sourceFileName,
                url: doc.sourceFileUrl,
                onOpen: () => _openFile(doc.sourceFileUrl),
                onUpload: _busy ? null : () => _upload('source'),
                uploadLabel: doc.sourceFileUrl == null ? 'Upload' : 'Replace',
              ),
              const SizedBox(height: 10),
              _fileRow(
                label: 'Signed Document',
                name: doc.signedFileName,
                url: doc.signedFileUrl,
                onOpen: () => _openFile(doc.signedFileUrl),
                onUpload: _busy ? null : () => _upload('signed'),
                uploadLabel: doc.signedFileUrl == null ? 'Upload' : 'Replace',
              ),
              if (doc.hasSignature) ...[
                const SizedBox(height: 10),
                Row(
                  children: const [
                    Icon(Icons.verified_rounded,
                        size: 16, color: AppColors.success),
                    SizedBox(width: 6),
                    Text(
                      'Digitally signed in-app',
                      style: TextStyle(
                        fontSize: 12,
                        color: AppColors.success,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ],
                ),
              ],
            ],
          ),
        ),
        const SizedBox(height: 16),
        _buildActions(doc),
        const SizedBox(height: 16),
        _buildHistory(doc),
        const SizedBox(height: 24),
      ],
    );
  }

  Widget _infoRow(String label, String? value) {
    if (value == null || value.trim().isEmpty) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 110,
            child: Text(
              label,
              style: const TextStyle(fontSize: 12, color: AppColors.textMuted),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: const TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w600,
                color: AppColors.textMain,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _fileRow({
    required String label,
    required String? name,
    required String? url,
    required VoidCallback onOpen,
    required VoidCallback? onUpload,
    required String uploadLabel,
  }) {
    return Row(
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                label,
                style: const TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: AppColors.textMain,
                ),
              ),
              const SizedBox(height: 2),
              Text(
                name ?? 'Not uploaded',
                style: const TextStyle(
                  fontSize: 11,
                  color: AppColors.textMuted,
                ),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
              ),
            ],
          ),
        ),
        if (url != null)
          TextButton.icon(
            onPressed: onOpen,
            icon: const Icon(Icons.open_in_new_rounded, size: 16),
            label: const Text('Open'),
          ),
        TextButton.icon(
          onPressed: onUpload,
          icon: const Icon(Icons.upload_file_rounded, size: 16),
          label: Text(uploadLabel),
        ),
      ],
    );
  }

  Widget _buildActions(BdDocumentModel doc) {
    if (!_canAct) {
      return const SizedBox.shrink();
    }
    return WacrmCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Actions',
            style: TextStyle(
              fontSize: 14,
              fontWeight: FontWeight.w700,
              color: AppColors.textMain,
            ),
          ),
          const SizedBox(height: 12),
          if (!doc.isSigned)
            WacrmButton(
              text: 'Send for Signature',
              icon: Icons.send_rounded,
              type: WacrmButtonType.outline,
              isLoading: _busy,
              onPressed: _sendForSignature,
            ),
          if (!doc.isSigned) const SizedBox(height: 10),
          if (!doc.isSigned)
            Row(
              children: [
                Expanded(
                  child: WacrmButton(
                    text: 'Sign Now',
                    icon: Icons.draw_rounded,
                    isLoading: _busy,
                    onPressed: _sign,
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: WacrmButton(
                    text: 'Reject',
                    icon: Icons.cancel_outlined,
                    type: WacrmButtonType.danger,
                    isLoading: _busy,
                    onPressed: _reject,
                  ),
                ),
              ],
            ),
          if (doc.isSigned)
            Row(
              children: const [
                Icon(Icons.check_circle_rounded,
                    color: AppColors.success, size: 18),
                SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'This document has been signed and is complete.',
                    style: TextStyle(
                      fontSize: 13,
                      color: AppColors.textMuted,
                    ),
                  ),
                ),
              ],
            ),
        ],
      ),
    );
  }

  Widget _buildHistory(BdDocumentModel doc) {
    if (doc.history.isEmpty) return const SizedBox.shrink();
    return WacrmCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Signing History',
            style: TextStyle(
              fontSize: 14,
              fontWeight: FontWeight.w700,
              color: AppColors.textMain,
            ),
          ),
          const SizedBox(height: 12),
          ...doc.history.map(
            (event) => Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Column(
                    children: [
                      Container(
                        width: 10,
                        height: 10,
                        margin: const EdgeInsets.only(top: 3),
                        decoration: const BoxDecoration(
                          color: AppColors.primary,
                          shape: BoxShape.circle,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          event.action.replaceAll('_', ' '),
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w700,
                            color: AppColors.textMain,
                          ),
                        ),
                        if ((event.note ?? '').isNotEmpty)
                          Text(
                            event.note!,
                            style: const TextStyle(
                              fontSize: 12,
                              color: AppColors.textMuted,
                            ),
                          ),
                        Text(
                          '${event.actorName ?? 'System'} • ${_formatWhen(event.createdAt)}',
                          style: const TextStyle(
                            fontSize: 11,
                            color: AppColors.textLight,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Signature capture
// ---------------------------------------------------------------------------
class _SignatureResult {
  _SignatureResult({required this.signatureData, required this.signedByName});

  final String signatureData;
  final String signedByName;
}

class _SignatureCaptureSheet extends StatefulWidget {
  const _SignatureCaptureSheet({required this.suggestedName});

  final String suggestedName;

  @override
  State<_SignatureCaptureSheet> createState() => _SignatureCaptureSheetState();
}

class _SignatureCaptureSheetState extends State<_SignatureCaptureSheet> {
  final TextEditingController _nameController = TextEditingController();
  final List<List<Offset>> _strokes = [];
  Size _padSize = Size.zero;
  bool _saving = false;

  @override
  void initState() {
    super.initState();
    _nameController.text = widget.suggestedName;
  }

  @override
  void dispose() {
    _nameController.dispose();
    super.dispose();
  }

  bool get _hasSignature => _strokes.any((stroke) => stroke.isNotEmpty);

  Future<void> _submit() async {
    if (!_hasSignature) return;
    setState(() => _saving = true);
    try {
      final dataUrl = await _exportPng();
      if (!mounted) return;
      Navigator.pop(
        context,
        _SignatureResult(
          signatureData: dataUrl,
          signedByName: _nameController.text.trim(),
        ),
      );
    } catch (_) {
      if (!mounted) return;
      setState(() => _saving = false);
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Could not capture the signature.')),
      );
    }
  }

  Future<String> _exportPng() async {
    final width = _padSize.width <= 0 ? 600.0 : _padSize.width;
    final height = _padSize.height <= 0 ? 220.0 : _padSize.height;
    final recorder = ui.PictureRecorder();
    final canvas = Canvas(recorder);
    canvas.drawRect(
      Rect.fromLTWH(0, 0, width, height),
      Paint()..color = Colors.white,
    );
    final paint = Paint()
      ..color = Colors.black
      ..strokeWidth = 3
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    for (final stroke in _strokes) {
      if (stroke.length == 1) {
        canvas.drawCircle(stroke.first, 1.6, Paint()..color = Colors.black);
        continue;
      }
      final path = Path()..moveTo(stroke.first.dx, stroke.first.dy);
      for (var i = 1; i < stroke.length; i++) {
        path.lineTo(stroke[i].dx, stroke[i].dy);
      }
      canvas.drawPath(path, paint);
    }
    final picture = recorder.endRecording();
    final image = await picture.toImage(width.toInt(), height.toInt());
    final data = await image.toByteData(format: ui.ImageByteFormat.png);
    if (data == null) throw Exception('render failed');
    return 'data:image/png;base64,${base64Encode(data.buffer.asUint8List())}';
  }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.only(
        left: 16,
        right: 16,
        top: 16,
        bottom: MediaQuery.of(context).viewInsets.bottom + 16,
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Sign Document',
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w800,
              color: AppColors.textMain,
            ),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _nameController,
            decoration: const InputDecoration(
              labelText: 'Signed by (name)',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          const Text(
            'Draw your signature below',
            style: TextStyle(fontSize: 12, color: AppColors.textMuted),
          ),
          const SizedBox(height: 6),
          LayoutBuilder(
            builder: (context, constraints) {
              _padSize = Size(constraints.maxWidth, 220);
              return Container(
                height: 220,
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: AppColors.border),
                ),
                child: GestureDetector(
                  onPanStart: (details) {
                    setState(() => _strokes.add([details.localPosition]));
                  },
                  onPanUpdate: (details) {
                    setState(() {
                      if (_strokes.isEmpty) {
                        _strokes.add([]);
                      }
                      _strokes.last.add(details.localPosition);
                    });
                  },
                  child: CustomPaint(
                    painter: _SignaturePainter(strokes: _strokes),
                    size: Size.infinite,
                  ),
                ),
              );
            },
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: WacrmButton(
                  text: 'Clear',
                  type: WacrmButtonType.outline,
                  onPressed: () => setState(_strokes.clear),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: WacrmButton(
                  text: 'Save Signature',
                  isLoading: _saving,
                  onPressed: _hasSignature ? _submit : null,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _SignaturePainter extends CustomPainter {
  _SignaturePainter({required this.strokes});

  final List<List<Offset>> strokes;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = Colors.black
      ..strokeWidth = 3
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    for (final stroke in strokes) {
      if (stroke.length == 1) {
        canvas.drawCircle(stroke.first, 1.6, Paint()..color = Colors.black);
        continue;
      }
      final path = Path()..moveTo(stroke.first.dx, stroke.first.dy);
      for (var i = 1; i < stroke.length; i++) {
        path.lineTo(stroke[i].dx, stroke[i].dy);
      }
      canvas.drawPath(path, paint);
    }
  }

  @override
  bool shouldRepaint(covariant _SignaturePainter oldDelegate) => true;
}

// ---------------------------------------------------------------------------
// Reject reason
// ---------------------------------------------------------------------------
class _RejectReasonDialog extends StatefulWidget {
  const _RejectReasonDialog();

  @override
  State<_RejectReasonDialog> createState() => _RejectReasonDialogState();
}

class _RejectReasonDialogState extends State<_RejectReasonDialog> {
  final TextEditingController _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Reject Document'),
      content: TextField(
        controller: _controller,
        maxLines: 3,
        decoration: const InputDecoration(
          labelText: 'Reason',
          border: OutlineInputBorder(),
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        TextButton(
          onPressed: () => Navigator.pop(context, _controller.text.trim()),
          child: const Text('Reject'),
        ),
      ],
    );
  }
}

// ---------------------------------------------------------------------------
// Assign document (Admin)
// ---------------------------------------------------------------------------
class _AssignDocumentDialog extends StatefulWidget {
  const _AssignDocumentDialog();

  @override
  State<_AssignDocumentDialog> createState() => _AssignDocumentDialogState();
}

class _AssignDocumentDialogState extends State<_AssignDocumentDialog> {
  final BdDocumentRepository _repository = BdDocumentRepository();
  final TextEditingController _title = TextEditingController();
  final TextEditingController _customer = TextEditingController();
  final TextEditingController _company = TextEditingController();
  final TextEditingController _phone = TextEditingController();
  final TextEditingController _email = TextEditingController();
  final TextEditingController _type = TextEditingController();
  final TextEditingController _notes = TextEditingController();

  List<Map<String, dynamic>> _employees = const [];
  int? _selectedEmployeeId;
  bool _loadingEmployees = true;
  bool _saving = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _loadEmployees();
  }

  @override
  void dispose() {
    _title.dispose();
    _customer.dispose();
    _company.dispose();
    _phone.dispose();
    _email.dispose();
    _type.dispose();
    _notes.dispose();
    super.dispose();
  }

  Future<void> _loadEmployees() async {
    try {
      final employees = await _repository.getAssignableEmployees();
      if (!mounted) return;
      setState(() {
        _employees = employees;
        _loadingEmployees = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e is ApiException ? e.message : '$e';
        _loadingEmployees = false;
      });
    }
  }

  Future<void> _save() async {
    if (_title.text.trim().isEmpty) {
      setState(() => _error = 'A document title is required.');
      return;
    }
    if (_selectedEmployeeId == null) {
      setState(() => _error = 'Select a BD employee to assign this document.');
      return;
    }
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      await _repository.createDocument({
        'title': _title.text.trim(),
        'document_type': _type.text.trim(),
        'customer_name': _customer.text.trim(),
        'company_name': _company.text.trim(),
        'phone': _phone.text.trim(),
        'email': _email.text.trim(),
        'notes': _notes.text.trim(),
        'assigned_employee_id': _selectedEmployeeId,
      });
      if (!mounted) return;
      Navigator.pop(context, true);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e is ApiException ? e.message : '$e';
        _saving = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Assign Document'),
      content: SizedBox(
        width: 360,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (_loadingEmployees)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 12),
                  child: CircularProgressIndicator(),
                )
              else
                DropdownButtonFormField<int>(
                  initialValue: _selectedEmployeeId,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Assign to BD employee',
                    border: OutlineInputBorder(),
                  ),
                  items: _employees
                      .map(
                        (e) => DropdownMenuItem<int>(
                          value: (e['id'] as num).toInt(),
                          child: Text(
                            e['name']?.toString() ?? 'Employee',
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                      )
                      .toList(),
                  onChanged: (value) =>
                      setState(() => _selectedEmployeeId = value),
                ),
              const SizedBox(height: 10),
              TextField(
                controller: _title,
                decoration: const InputDecoration(
                  labelText: 'Title *',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _type,
                decoration: const InputDecoration(
                  labelText: 'Document type',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _customer,
                decoration: const InputDecoration(
                  labelText: 'Customer name',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _company,
                decoration: const InputDecoration(
                  labelText: 'Company name',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _phone,
                decoration: const InputDecoration(
                  labelText: 'Phone',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _email,
                decoration: const InputDecoration(
                  labelText: 'Email',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _notes,
                maxLines: 2,
                decoration: const InputDecoration(
                  labelText: 'Notes',
                  border: OutlineInputBorder(),
                ),
              ),
              if (_error != null) ...[
                const SizedBox(height: 10),
                Text(
                  _error!,
                  style: const TextStyle(
                    color: AppColors.danger,
                    fontSize: 12,
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _saving ? null : () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        TextButton(
          onPressed: _saving || _loadingEmployees ? null : _save,
          child: _saving
              ? const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : const Text('Assign'),
        ),
      ],
    );
  }
}

String _formatWhen(String? iso) {
  if (iso == null || iso.isEmpty) return '—';
  final parsed = DateTime.tryParse(iso);
  if (parsed == null) return iso;
  return DateFormat('dd MMM yyyy, hh:mm a').format(parsed.toLocal());
}
