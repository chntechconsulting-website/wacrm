import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../../../core/constants/app_colors.dart';
import '../../../core/services/doocti_call_service.dart';
import '../../../core/services/automatic_call_sync_service.dart';
import '../../../core/services/mobile_call_recording_manager.dart';
import '../../../core/services/mobile_recording_service.dart';
import '../../../core/services/mobile_sim_call_service.dart';
import '../../../core/services/office_sim_service.dart';
import '../../../core/services/pending_recording_upload_queue.dart';
import '../../../core/services/recording_upload_service.dart';
import '../../../core/utils/backend_datetime.dart';
import '../../../core/utils/date_formatter.dart';
import '../../../core/widgets/empty_state.dart';
import '../../../core/widgets/error_view.dart';
import '../../../core/widgets/loading_indicator.dart';
import '../../../core/widgets/pingo_mascot_widget.dart';
import '../../../core/widgets/wacrm_badge.dart';
import '../../../core/widgets/wacrm_button.dart';
import '../../../core/widgets/wacrm_card.dart';
import '../../../core/widgets/wacrm_text_field.dart';
import '../providers/calls_provider.dart';
import '../models/call_log_model.dart';
import '../../auth/providers/auth_provider.dart';
import 'dialer_screen.dart';

class CallLogsScreen extends StatefulWidget {
  const CallLogsScreen({super.key});

  @override
  State<CallLogsScreen> createState() => _CallLogsScreenState();
}

class _CallLogsScreenState extends State<CallLogsScreen>
    with WidgetsBindingObserver {
  bool _handlingSharedRecording = false;
  bool _processingRecordings = false;
  bool _recordingSetupBusy = false;
  bool _recordingSetupPrompted = false;
  bool _refreshingRecordingCapability = false;
  RecordingCapability? _recordingCapability;
  MobileSimPermissionStatus? _permissionStatus;
  bool _permissionBusy = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    MobileRecordingService.setSharedHandler(
      (_) => _maybeHandleSharedRecording(),
    );
    _refreshCallLogPermission();
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      await context.read<CallsProvider>().fetchCalls();
      if (!mounted) return;
      await _processPendingRecordings();
      if (!mounted) return;
      await _refreshRecordingSetup(offerSetup: true);
      if (mounted) _maybeHandleSharedRecording();
    });
  }

  Future<void> _refreshCallLogPermission() async {
    if (!MobileSimCallService.isSupported) return;
    try {
      final status = await MobileSimCallService.permissionStatus();
      if (mounted) setState(() => _permissionStatus = status);
    } catch (_) {
      // Leave the banner hidden when the platform cannot report permissions.
    }
  }

  Future<void> _requestCallLogPermission() async {
    if (_permissionBusy) return;
    setState(() => _permissionBusy = true);
    MobileSimPermissionStatus status;
    try {
      status = await MobileSimCallService.permissionStatus();
      if (!status.readCallLog) {
        status = await MobileSimCallService.requestPermissions();
      }
    } catch (_) {
      if (mounted) setState(() => _permissionBusy = false);
      return;
    }
    if (!mounted) return;
    setState(() {
      _permissionStatus = status;
      _permissionBusy = false;
    });
    if (status.readCallLog) return;
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text(
          'Call-log access is off',
          style: TextStyle(fontWeight: FontWeight.w700),
        ),
        content: const Text(
          'Android needs call-log access before incoming and outgoing device '
          'calls can be synchronized to the CRM. Open App settings and allow '
          'Phone / Call logs access for WACRM.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Not now'),
          ),
          TextButton(
            onPressed: () {
              Navigator.pop(ctx);
              MobileSimCallService.openAppSettings();
            },
            child: const Text('Open settings'),
          ),
        ],
      ),
    );
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    MobileRecordingService.setSharedHandler(null);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _refreshCallLogPermission();
      _handleRecordingResume();
      _maybeHandleSharedRecording();
    }
  }

  Future<void> _handleRecordingResume() async {
    await _processPendingRecordings();
    if (!mounted) return;
    await _refreshRecordingSetup(offerSetup: true);
  }

  /// Re-queues recent PENDING_SYNC/UPLOAD_FAILED calls (including rows synced
  /// by an older app version) and processes due recording tasks. The queue is
  /// durable, so a call whose dialer has not written its file yet stays here
  /// until WorkManager or the next foreground pass can retry it.
  ///
  /// [repair] is only set by explicit folder (re)authorization: it widens the
  /// scan and reactivates terminal tasks for this manual repair pass.
  Future<void> _processPendingRecordings({
    bool forceRetry = false,
    bool repair = false,
  }) async {
    if (_processingRecordings || !mounted) return;
    _processingRecordings = true;
    try {
      final provider = context.read<CallsProvider>();
      final employeeKey = _employeeKey;
      await RecordingUploadService.enqueueFromCalls(
        provider.calls,
        employeeKey: employeeKey,
        includeUnavailable: repair,
        includeVerificationFailed: repair,
        pendingMaxAge: repair
            ? RecordingUploadService.manualRepairMaxAge
            : const Duration(hours: 24),
        failedMaxAge: repair
            ? RecordingUploadService.manualRepairMaxAge
            : const Duration(days: 7),
        reactivateQueueEntries: repair,
      );
      final result = await RecordingUploadService.processQueue(
        employeeKey: employeeKey,
        callsProvider: provider,
        forceRetry: forceRetry,
        reactivateTerminal: repair,
      );
      if (result.uploaded > 0 && mounted) {
        await provider.fetchCalls(showLoading: false);
      }
      if (result.retryablePending > 0) {
        await AutomaticCallSyncService.scheduleOneOffSync();
      }
    } catch (_) {
      // The durable queue keeps the task for the next pass.
    } finally {
      _processingRecordings = false;
    }
  }

  int _pendingMobileRecordingCount(List<CallLogModel> calls) {
    return calls.where((call) {
      if (!call.isMobile) return false;
      return call.recordingSyncStatus == RecordingSyncStatus.pendingSync ||
          call.recordingSyncStatus == RecordingSyncStatus.uploadFailed;
    }).length;
  }

  bool _needsRecordingFolderSetup(RecordingCapability capability) {
    if (capability.googlePhoneStorageRestricted) return false;
    if (capability.recordingsFolderNeedsReselection) return true;
    return !capability.recordingsFolderConfigured &&
        (!capability.audioPermission ||
            capability.mediaStoreRecordingCount == 0);
  }

  Future<void> _refreshRecordingSetup({bool offerSetup = false}) async {
    if (_refreshingRecordingCapability || !mounted) return;
    _refreshingRecordingCapability = true;
    try {
      final capability = await MobileCallRecordingManager.capability();
      if (!mounted) return;
      setState(() => _recordingCapability = capability);
      if (offerSetup) await _maybeOfferRecordingSetup(capability);
    } catch (_) {
      // The normal recording controls remain available if diagnostics fail.
    } finally {
      _refreshingRecordingCapability = false;
    }
  }

  Future<void> _maybeOfferRecordingSetup(RecordingCapability capability) async {
    if (_recordingSetupPrompted || !mounted) return;
    final calls = context.read<CallsProvider>().calls;
    final pending = _pendingMobileRecordingCount(calls);
    if (pending == 0 || !_needsRecordingFolderSetup(capability)) return;

    _recordingSetupPrompted = true;
    final chooseFolder = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text(
          'Enable automatic call recordings',
          style: TextStyle(fontWeight: FontWeight.w700),
        ),
        content: Text(
          capability.recordingsFolderNeedsReselection
              ? 'Android revoked access to the recordings folder. Choose the '
                    'folder again once to sync $pending pending call'
                    '${pending == 1 ? '' : 's'} automatically. WACRM never '
                    'records calls itself.'
              : 'WACRM uploads call recordings created by this phone\'s '
                    'dialer. Android requires one-time access to the folder '
                    'where recordings are saved. Choose that folder once to '
                    'sync $pending pending call'
                    '${pending == 1 ? '' : 's'} automatically. WACRM never '
                    'records calls itself.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Later'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Choose folder'),
          ),
        ],
      ),
    );
    if (chooseFolder == true && mounted) {
      await _openRecordingFolderSetup();
    }
  }

  Future<void> _openRecordingFolderSetup() async {
    if (_recordingSetupBusy || !mounted) return;
    setState(() => _recordingSetupBusy = true);
    try {
      await _chooseRecordingsFolder();
    } finally {
      if (mounted) setState(() => _recordingSetupBusy = false);
    }
  }

  /// Offers a recording shared into WACRM from the OEM dialer / file manager.
  Future<void> _maybeHandleSharedRecording() async {
    if (_handlingSharedRecording || !mounted) return;
    _handlingSharedRecording = true;
    try {
      final shared = await MobileRecordingService.consumeShared();
      if (shared == null || !mounted) return;

      final provider = context.read<CallsProvider>();
      var mobileCalls = provider.calls
          .where((call) => call.isMobile)
          .take(12)
          .toList();
      if (mobileCalls.isEmpty) {
        await provider.fetchCalls(showLoading: false);
        if (!mounted) return;
        mobileCalls = provider.calls
            .where((call) => call.isMobile)
            .take(12)
            .toList();
      }
      if (mobileCalls.isEmpty) {
        await showDialog<void>(
          context: context,
          builder: (ctx) => AlertDialog(
            title: const Text(
              'Recording received',
              style: TextStyle(fontWeight: FontWeight.w700),
            ),
            content: const Text(
              'No Mobile SIM call logs were found to attach this recording to. '
              'Make a call first, then share the recording again.',
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(ctx),
                child: const Text('OK'),
              ),
            ],
          ),
        );
        return;
      }

      final selectedCall = await showModalBottomSheet<CallLogModel>(
        context: context,
        isScrollControlled: true,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
        ),
        builder: (ctx) => SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 14, 16, 18),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Attach shared recording',
                  style: TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textMain,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  '${shared.name} (${shared.sizeLabel}) — choose the Mobile SIM '
                  'call it belongs to.',
                  style: const TextStyle(
                    fontSize: 12,
                    color: AppColors.textMuted,
                  ),
                ),
                const SizedBox(height: 12),
                ConstrainedBox(
                  constraints: const BoxConstraints(maxHeight: 360),
                  child: ListView.separated(
                    shrinkWrap: true,
                    itemCount: mobileCalls.length,
                    separatorBuilder: (_, __) => const SizedBox(height: 8),
                    itemBuilder: (_, index) {
                      final call = mobileCalls[index];
                      return Material(
                        color: AppColors.background,
                        borderRadius: BorderRadius.circular(14),
                        child: InkWell(
                          borderRadius: BorderRadius.circular(14),
                          onTap: () => Navigator.pop(ctx, call),
                          child: Padding(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 12,
                              vertical: 10,
                            ),
                            child: Row(
                              children: [
                                const Icon(
                                  Icons.sim_card_rounded,
                                  size: 18,
                                  color: Color(0xFF059669),
                                ),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        call.leadName ?? call.customerNumber,
                                        style: const TextStyle(
                                          fontSize: 13,
                                          fontWeight: FontWeight.w700,
                                        ),
                                      ),
                                      Text(
                                        '${call.customerNumber} • '
                                        '${DateFormatter.formatDateTime(call.createdAt)}',
                                        style: const TextStyle(
                                          fontSize: 11,
                                          color: AppColors.textMuted,
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      );
                    },
                  ),
                ),
              ],
            ),
          ),
        ),
      );
      if (selectedCall == null || !mounted) return;

      final consented = await RecordingConsentService.ensureConsent(
        context,
        employeeKey: _employeeKey,
      );
      if (!consented || !mounted) return;

      final outcome = await RecordingUploadService.uploadPickedRecording(
        callId: selectedCall.id,
        employeeKey: _employeeKey,
        recording: _importedFromPicked(shared),
        phone: selectedCall.customerNumber,
        startedAt: _startedAtFor(selectedCall),
        endedAt: _endedAtFor(selectedCall),
        durationSeconds: selectedCall.durationSeconds,
        direction: selectedCall.callType,
        nativeReference: selectedCall.nativeCallReference,
        simAccountId: selectedCall.effectiveSimAccountId,
        simSubscriptionId: selectedCall.effectiveSimSubscriptionId,
      );
      if (!mounted) return;
      final uploaded =
          outcome == RecordingUploadOutcome.uploaded ||
          outcome == RecordingUploadOutcome.duplicate;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(_outcomeMessage(outcome)),
          backgroundColor: uploaded
              ? const Color(0xFF10B981)
              : const Color(0xFFDC2626),
        ),
      );
      if (uploaded) {
        await provider.fetchCalls(showLoading: false);
      } else {
        await AutomaticCallSyncService.scheduleOneOffSync();
      }
    } finally {
      _handlingSharedRecording = false;
    }
  }

  String get _employeeKey =>
      context.read<AuthProvider>().currentUser?.id.toString() ?? 'default';

  Future<void> _attachRecording(CallLogModel call) async {
    // Verify the call belongs to the registered Office SIM before the picker or
    // matcher runs. Personal-SIM recordings must never be offered for import.
    final mapping = await OfficeSimService.fetch();
    if (mapping != null) {
      final allowed =
          mapping.isVerified &&
          OfficeSimService.callMatches(
            mapping,
            simAccountId: call.effectiveSimAccountId,
            subscriptionId: call.effectiveSimSubscriptionId,
          );
      if (!allowed) {
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              mapping.isVerified
                  ? 'This call was not handled by your registered Office SIM. '
                        'Its recording cannot be imported.'
                  : 'Your Office SIM must be re-verified before recordings can '
                        'be imported.',
            ),
            backgroundColor: const Color(0xFFB45309),
          ),
        );
        return;
      }
    }

    final employeeKey = _employeeKey;
    final consented = await RecordingConsentService.ensureConsent(
      context,
      employeeKey: employeeKey,
    );
    if (!consented || !mounted) return;

    final capability = await MobileCallRecordingManager.capability();
    if (!mounted) return;

    var choice = await showModalBottomSheet<String>(
      context: context,
      backgroundColor: AppColors.card,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(18)),
      ),
      builder: (ctx) => SafeArea(
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const SizedBox(height: 8),
              if (capability.googlePhoneStorageRestricted)
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
                  child: Text(
                    googlePhoneRecordingRestrictionMessage,
                    style: const TextStyle(
                      fontSize: 11.5,
                      height: 1.4,
                      color: Color(0xFFB45309),
                    ),
                  ),
                ),
              if (capability.audioPermission ||
                  capability.recordingsFolderAccessible)
                ListTile(
                  leading: const Icon(Icons.manage_search_rounded),
                  title: const Text('Find on this device'),
                  subtitle: Text(
                    capability.googlePhoneStorageRestricted
                        ? 'Only files already exported to shared storage or the '
                              'selected folder can be found. Google Phone private '
                              'recordings are not searchable.'
                        : capability.recordingsFolderAccessible &&
                              capability.audioPermission
                        ? 'Search Android media storage and '
                              '${capability.recordingsFolderName ?? 'your recordings folder'}. '
                              'Only an exact match is attached.'
                        : capability.recordingsFolderAccessible
                        ? 'Search ${capability.recordingsFolderName ?? 'your recordings folder'} '
                              'for this call. Only an exact match is attached.'
                        : capability.mediaStoreRecordingCount > 0
                        ? '${capability.mediaStoreRecordingCount} readable recording(s) '
                              'in Android media storage. Only an exact match is attached.'
                        : 'No readable recordings in Android media storage yet. '
                              'Choose the recordings folder or a file.',
                  ),
                  onTap: () => Navigator.pop(ctx, 'auto'),
                )
              else if (capability.googlePhoneStorageRestricted)
                ListTile(
                  leading: const Icon(Icons.lock_outline_rounded),
                  title: const Text('Google Phone recording is private'),
                  subtitle: const Text(
                    'Use Share in Google Phone to send it to WACRM, or choose '
                    'the recording file.',
                  ),
                  onTap: () => Navigator.pop(ctx, 'file'),
                )
              else if (capability.recordingsFolderNeedsReselection)
                ListTile(
                  leading: const Icon(Icons.folder_off_rounded),
                  title: const Text('Re-authorize recordings folder'),
                  subtitle: Text(
                    capability.recordingsFolderError ??
                        'Access to '
                            '${capability.recordingsFolderName ?? 'the recordings folder'} '
                            'was revoked or is no longer valid. Choose it again once.',
                  ),
                  onTap: () => Navigator.pop(ctx, 'folder'),
                )
              else
                ListTile(
                  leading: const Icon(Icons.lock_open_rounded),
                  title: const Text('Allow audio file search'),
                  subtitle: const Text(
                    'Grant read-only audio access so WACRM can look for the '
                    'dialer recording. You can still use the file picker.',
                  ),
                  onTap: () => Navigator.pop(ctx, 'grant'),
                ),
              ListTile(
                leading: const Icon(Icons.folder_special_rounded),
                title: Text(
                  capability.recordingsFolderNeedsReselection
                      ? 'Re-authorize recordings folder'
                      : capability.recordingsFolderConfigured
                      ? 'Change recordings folder'
                      : 'Choose recordings folder',
                ),
                subtitle: Text(
                  capability.recordingsFolderNeedsReselection
                      ? 'Folder access needs re-authorization: '
                            '${capability.recordingsFolderName ?? 'selected folder'}. '
                            'Choose it again once.'
                      : capability.recordingsFolderConfigured
                      ? 'Current: ${capability.recordingsFolderName ?? 'selected folder'}'
                      : 'For phones that save recordings outside Android media storage.',
                ),
                onTap: () => Navigator.pop(ctx, 'folder'),
              ),
              ListTile(
                leading: const Icon(Icons.folder_open_rounded),
                title: const Text('Choose a recording file'),
                subtitle: const Text(
                  'Open the system document picker (user-authorised access)',
                ),
                onTap: () => Navigator.pop(ctx, 'file'),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 12),
                child: Text(
                  capability.googlePhoneStorageRestricted
                      ? 'Google Phone recordings must be shared from Google '
                            'Phone or chosen with the file picker. WACRM never '
                            'records calls itself.'
                      : capability.recordingsFolderNeedsReselection
                      ? 'The selected folder is no longer accessible. Choose '
                            'it again once to restore automatic uploads; WACRM '
                            'never records calls itself.'
                      : capability.recordingsFolderAccessible
                      ? 'WACRM scans the selected folder for exact matches. '
                            'It never records calls itself.'
                      : capability.mediaStoreRecordingCount == 0 &&
                            capability.audioPermission
                      ? 'Samsung/Vivo/Oppo may keep recordings in a folder '
                            'Android media scan does not index. Choose the '
                            'recordings folder, or use Choose a file.'
                      : 'WACRM never records calls. It only imports a file your '
                            'phone already created.',
                  style: const TextStyle(
                    fontSize: 11.5,
                    height: 1.4,
                    color: AppColors.textMuted,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
    if (!mounted || choice == null) return;

    if (choice == 'grant') {
      final status = await MobileSimCallService.requestPermissions();
      if (!mounted) return;
      if (status.readMediaAudio) {
        await _attachRecording(call);
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              'Audio access was not granted. You can still choose the '
              'recordings folder or import a file.',
            ),
            backgroundColor: Color(0xFFB45309),
          ),
        );
      }
      return;
    }

    if (choice == 'folder') {
      final selected = await _chooseRecordingsFolder();
      if (!selected || !mounted) return;
      // The folder is now available to the automatic matcher; continue with
      // the same search instead of asking the employee to reopen the sheet.
      choice = 'auto';
    }

    ImportedCallRecording? recording;
    if (choice == 'auto') {
      final started = _startedAtFor(call);
      if (started == null) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              'This call has no start time, so a recording cannot be matched '
              'safely. Nothing was attached.',
            ),
            backgroundColor: Color(0xFFB45309),
          ),
        );
        return;
      }
      recording = await MobileCallRecordingManager.findRecordingForCall(
        phone: call.customerNumber,
        startedAt: started,
        endedAt: _endedAtFor(call),
        durationSeconds: call.durationSeconds,
      );
      if (recording == null) {
        // Keep a durable task: the dialer may index the file later, and the
        // same queue retries it automatically with WorkManager.
        await RecordingUploadService.enqueueForCall(
          callId: call.id,
          employeeKey: employeeKey,
          phone: call.customerNumber,
          startedAt: started,
          endedAt: _endedAtFor(call),
          durationSeconds: call.durationSeconds,
          direction: call.callType,
          nativeReference: call.nativeCallReference,
          simAccountId: call.effectiveSimAccountId,
          simSubscriptionId: call.effectiveSimSubscriptionId,
          source: 'MANUAL',
          reactivateTerminal: true,
        );
        await AutomaticCallSyncService.scheduleOneOffSync();
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              capability.googlePhoneStorageRestricted
                  ? 'Google Phone Storage Restricted. '
                        '$googlePhoneRecordingRestrictionMessage Automatic '
                        'retrieval is not possible for this call; use Share or '
                        'manual import.'
                  : 'No unambiguous device recording was found yet. The call '
                        'stays queued and WACRM will retry automatically. If your '
                        'phone saves recordings in its own folder, choose that '
                        'folder once in Import recording.',
            ),
            backgroundColor: const Color(0xFFB45309),
          ),
        );
        return;
      }
    } else {
      final picked = await _pickRecordingSafely();
      if (!mounted) return;
      if (picked.cancelled || picked.recording == null) return;
      recording = picked.recording;
    }

    if (!mounted || recording == null) return;

    final outcome = await RecordingUploadService.uploadRecordingForCall(
      callId: call.id,
      employeeKey: employeeKey,
      phone: call.customerNumber,
      startedAt: _startedAtFor(call) ?? DateTime.now().toUtc(),
      endedAt: _endedAtFor(call),
      durationSeconds: call.durationSeconds,
      recording: recording,
      direction: call.callType,
      nativeReference: call.nativeCallReference,
      simAccountId: call.effectiveSimAccountId,
      simSubscriptionId: call.effectiveSimSubscriptionId,
    );
    if (!mounted) return;
    final uploaded =
        outcome == RecordingUploadOutcome.uploaded ||
        outcome == RecordingUploadOutcome.duplicate;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(_outcomeMessage(outcome)),
        backgroundColor: uploaded
            ? const Color(0xFF10B981)
            : const Color(0xFFDC2626),
      ),
    );
    await context.read<CallsProvider>().fetchCalls(showLoading: false);
    if (!uploaded) {
      await AutomaticCallSyncService.scheduleOneOffSync();
    }
  }

  Future<bool> _chooseRecordingsFolder() async {
    final result = await MobileCallRecordingManager.pickRecordingsFolder();
    if (!mounted) return false;
    if (result.selected) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            result.persisted
                ? 'Recordings folder set to ${result.folderName}. WACRM will '
                      'search it automatically for new calls.'
                : 'Recordings folder set to ${result.folderName} for this '
                      'session only. Android did not persist access; choose the '
                      'folder again if access is lost after restarting.',
          ),
          backgroundColor: result.persisted
              ? const Color(0xFF10B981)
              : const Color(0xFFB45309),
        ),
      );
      await AutomaticCallSyncService.scheduleOneOffSync();
      // Re-authorizing the folder should immediately retry pending calls
      // (including older unavailable/failed calls) instead of waiting for
      // their previous backoff window.
      await _processPendingRecordings(forceRetry: true, repair: true);
      if (mounted) await _refreshRecordingSetup();
      return true;
    }
    if (!result.cancelled) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            result.error ?? 'Android did not grant access to that folder.',
          ),
          backgroundColor: const Color(0xFFB45309),
        ),
      );
    }
    return false;
  }

  Future<void> _clearRecordingsFolder() async {
    final cleared = await MobileCallRecordingManager.clearRecordingsFolder();
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          cleared
              ? 'Recordings folder access removed.'
              : 'The recordings folder could not be removed.',
        ),
        backgroundColor: cleared
            ? const Color(0xFF10B981)
            : const Color(0xFFB45309),
      ),
    );
  }

  DateTime? _startedAtFor(CallLogModel call) {
    final raw = call.startedAt ?? call.createdAt;
    return parseBackendDateTime(raw);
  }

  DateTime? _endedAtFor(CallLogModel call) {
    return parseBackendDateTime(call.endedAt);
  }

  ImportedCallRecording _importedFromPicked(PickedRecording picked) {
    final seconds = picked.durationSeconds ?? 0;
    return ImportedCallRecording(
      path: picked.path,
      name: picked.name,
      size: picked.size,
      mimeType: picked.mimeType,
      durationMs: seconds * 1000,
      checksum: picked.checksum,
      source: 'SHARED',
      verified: seconds > 0,
    );
  }

  Future<RecordingPickResult> _pickRecordingSafely() async {
    try {
      return await MobileCallRecordingManager.pickRecordingFile();
    } on PlatformException catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              error.message ??
                  'The selected file could not be verified as a recording.',
            ),
            backgroundColor: const Color(0xFFDC2626),
          ),
        );
      }
      return RecordingPickResult.empty;
    }
  }

  String _outcomeMessage(RecordingUploadOutcome outcome) {
    switch (outcome) {
      case RecordingUploadOutcome.uploaded:
        return 'Recording verified, uploaded and linked to this call.';
      case RecordingUploadOutcome.duplicate:
        return 'This recording is already linked to the call.';
      case RecordingUploadOutcome.consentRequired:
        return 'Recording consent is required before importing.';
      case RecordingUploadOutcome.verificationFailed:
        return 'Recording verification failed. The file was not attached.';
      case RecordingUploadOutcome.uploadFailed:
        return 'Recording upload failed. The call stays marked for retry.';
    }
  }

  Future<void> _showRecordingCapability() async {
    final capability = await MobileCallRecordingManager.capability();
    if (!mounted) return;

    final employeeKey = _employeeKey;
    final queue = PendingRecordingUploadQueue(employeeKey);
    await queue.reload();
    if (!mounted) return;
    final pendingUploads = queue.entries;
    String? lastFailure;
    for (final entry in pendingUploads.reversed) {
      final detail = (entry.lastStatusDetail ?? '').trim();
      final error = (entry.lastError ?? '').trim();
      if (detail.isNotEmpty) {
        lastFailure = detail;
        break;
      }
      if (error.isNotEmpty) {
        lastFailure = error;
        break;
      }
    }

    final loadedCalls = context.read<CallsProvider>().calls;
    final loadedMobileCalls = loadedCalls
        .where((call) => call.isMobile)
        .toList();
    final synchronizedCount = loadedMobileCalls
        .where((call) => call.hasRecording)
        .length;
    final compatibility = capability.compatibilityStatus;
    final detectedLabel = capability.detectedRecordingCount == 0
        ? 'None accessible in the last 30 days'
        : [
            if (capability.mediaStoreRecordingCount > 0)
              '${capability.mediaStoreRecordingCount} in media storage',
            if (capability.folderRecordingCount > 0)
              '${capability.folderRecordingCount} in the selected folder',
          ].join(' • ');
    final suggestedFolders = capability.recordingFolderSuggestions
        .map(
          (hint) =>
              hint.label.isEmpty ? hint.path : '${hint.path} — ${hint.label}',
        )
        .join('\n');
    final failureLabel = (lastFailure ?? '').trim().isEmpty
        ? 'None'
        : lastFailure!;

    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text(
          'Call recording support',
          style: TextStyle(fontWeight: FontWeight.w700),
        ),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              _compatibilityBanner(compatibility),
              if (capability.recordingsFolderNeedsReselection)
                Container(
                  width: double.infinity,
                  margin: const EdgeInsets.only(bottom: 10),
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 8,
                  ),
                  decoration: BoxDecoration(
                    color: AppColors.warningLight,
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Text(
                    'Recordings folder access needs re-authorization. '
                    '${capability.recordingsFolderError ?? 'Choose the folder again once.'}',
                    style: const TextStyle(
                      fontSize: 12,
                      height: 1.35,
                      fontWeight: FontWeight.w600,
                      color: AppColors.warning,
                    ),
                  ),
                ),
              _capabilityRow('Device', capability.platformLabel),
              _capabilityRow(
                'Android',
                '${capability.androidVersion} (API ${capability.androidSdk})',
              ),
              _capabilityRow('OEM family', capability.oemFamily),
              _capabilityRow('Default dialer', capability.dialerLabel),
              if (capability.googlePhoneInstalled)
                _capabilityRow(
                  'Google Phone',
                  capability.defaultDialerIsGooglePhone
                      ? 'Default dialer — recordings in app-private storage'
                      : 'Installed (not the default dialer)',
                ),
              _capabilityRow('Automatic sync', capability.automaticSyncLabel),
              _capabilityRow('OEM support', capability.oemSupportLabel),
              _capabilityRow(
                'Audio permission',
                capability.audioPermission ? 'Granted' : 'Not granted',
              ),
              _capabilityRow(
                RecordingCompatibilityStatus.recordingDetected.label,
                detectedLabel,
              ),
              _capabilityRow(
                'Recordings folder',
                capability.recordingsFolderConfigured
                    ? (capability.recordingsFolderName ?? 'Selected')
                    : 'Not selected',
              ),
              _capabilityRow(
                'Folder permission',
                capability.recordingsFolderPermissionLabel,
              ),
              if ((capability.recordingsFolderError ?? '').trim().isNotEmpty)
                _capabilityRow(
                  'Folder error',
                  capability.recordingsFolderError!.trim(),
                ),
              _capabilityRow(
                'Battery optimization',
                capability.batteryOptimizationStatusLabel,
              ),
              if (capability.backgroundRestrictionGuidance.trim().isNotEmpty)
                _capabilityRow(
                  'Background limits',
                  capability.backgroundRestrictionGuidance,
                ),
              _capabilityRow(
                'Last background sync',
                capability.lastBackgroundSyncLabel,
              ),
              _capabilityRow(
                'Media folders',
                capability.recordingFolderHints.isEmpty
                    ? 'None detected'
                    : capability.recordingFolderHints.join(', '),
              ),
              if (suggestedFolders.isNotEmpty)
                _capabilityRow('Suggested folders', suggestedFolders),
              _capabilityRow(
                RecordingCompatibilityStatus.uploadPending.label,
                pendingUploads.isEmpty
                    ? 'None'
                    : '${pendingUploads.length} recording(s) queued',
              ),
              _capabilityRow(
                RecordingCompatibilityStatus.recordingSynchronized.label,
                synchronizedCount == 0
                    ? 'None in loaded Mobile SIM calls'
                    : '$synchronizedCount of ${loadedMobileCalls.length} '
                          'loaded Mobile SIM call(s)',
              ),
              _capabilityRow('Last failure', failureLabel),
              Wrap(
                spacing: 4,
                children: [
                  TextButton.icon(
                    onPressed: () async {
                      Navigator.pop(ctx);
                      final selected = await _chooseRecordingsFolder();
                      if (selected && mounted) _showRecordingCapability();
                    },
                    icon: const Icon(Icons.folder_special_rounded, size: 18),
                    label: Text(
                      capability.recordingsFolderNeedsReselection
                          ? 'Re-authorize folder'
                          : capability.recordingsFolderConfigured
                          ? 'Change folder'
                          : 'Choose folder',
                    ),
                  ),
                  if (capability.recordingsFolderConfigured)
                    TextButton.icon(
                      onPressed: () async {
                        Navigator.pop(ctx);
                        await _clearRecordingsFolder();
                        if (mounted) _showRecordingCapability();
                      },
                      icon: const Icon(Icons.folder_off_rounded, size: 18),
                      label: const Text('Remove'),
                    ),
                  if (!capability.batteryOptimizationIgnored)
                    TextButton.icon(
                      onPressed: () async {
                        Navigator.pop(ctx);
                        await MobileSimCallService.openBatteryOptimizationSettings();
                      },
                      icon: const Icon(Icons.battery_alert_rounded, size: 18),
                      label: const Text('Battery settings'),
                    ),
                ],
              ),
              const SizedBox(height: 10),
              const Text(
                RecordingConsentService.disclosureText,
                style: TextStyle(fontSize: 12, height: 1.4),
              ),
              if (capability.notes.isNotEmpty) ...[
                const SizedBox(height: 10),
                ...capability.notes.map(
                  (note) => Padding(
                    padding: const EdgeInsets.only(bottom: 6),
                    child: Text(
                      '• $note',
                      style: const TextStyle(fontSize: 11.5, height: 1.35),
                    ),
                  ),
                ),
              ],
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () {
              final diagnostics = [
                'device=${capability.platformLabel}',
                'android=${capability.androidVersion} (API ${capability.androidSdk})',
                'oem=${capability.oemFamily}',
                'defaultDialer=${capability.dialerLabel}',
                'defaultDialerIsGooglePhone=${capability.defaultDialerIsGooglePhone}',
                'googlePhoneInstalled=${capability.googlePhoneInstalled}',
                'googlePhoneStorageRestricted=${capability.googlePhoneStorageRestricted}',
                'audioPermission=${capability.audioPermission}',
                'recordingsFolder=${capability.recordingsFolderConfigured ? (capability.recordingsFolderName ?? "selected") : "none"}',
                'folderPermissionState=${capability.recordingsFolderPermissionState}',
                'folderPersisted=${capability.recordingsFolderPersisted}',
                'folderAccessible=${capability.recordingsFolderAccessible}',
                'folderNeedsReselection=${capability.recordingsFolderNeedsReselection}',
                'folderError=${capability.recordingsFolderError ?? ""}',
                'folderSelectedAt=${capability.recordingsFolderSelectedAt}',
                'batteryOptimizationIgnored=${capability.batteryOptimizationIgnored}',
                'backgroundGuidance=${capability.backgroundRestrictionGuidance}',
                'lastBackgroundSyncAt=${capability.lastBackgroundSyncAt}',
                'lastBackgroundSyncSuccess=${capability.lastBackgroundSyncSuccess}',
                'lastBackgroundSyncRetry=${capability.lastBackgroundSyncRetry}',
                'lastBackgroundSyncError=${capability.lastBackgroundSyncError ?? ""}',
                'lastBackgroundSyncSynced=${capability.lastBackgroundSyncSynced}',
                'lastBackgroundSyncRecordingsPending=${capability.lastBackgroundSyncRecordingsPending}',
                'lastBackgroundSyncFolderState=${capability.lastBackgroundSyncFolderState ?? ""}',
                'capability=${capability.recordingCapability}',
                'compatibility=${compatibility.code}',
                'compatibilityLabel=${compatibility.label}',
                'readableRecordings=${capability.mediaStoreRecordingCount}',
                'folderRecordings=${capability.folderRecordingCount}',
                'detectedRecordings=${capability.detectedRecordingCount}',
                'pendingUploads=${pendingUploads.length}',
                'synchronizedMobileCalls=$synchronizedCount',
                'loadedMobileCalls=${loadedMobileCalls.length}',
                'lastFailure=$failureLabel',
                'folders=${capability.recordingFolderHints.join("|")}',
                'suggestedFolders=${capability.recordingFolderSuggestions.map((hint) => hint.path).join("|")}',
                'recorders=${capability.oemRecorderPackages.join("|")}',
                'notes=${capability.notes.join(" | ")}',
              ].join('\n');
              Clipboard.setData(ClipboardData(text: diagnostics));
              ScaffoldMessenger.of(context).showSnackBar(
                const SnackBar(
                  content: Text('Recording diagnostics copied.'),
                  backgroundColor: Color(0xFF10B981),
                ),
              );
            },
            child: const Text('Copy diagnostics'),
          ),
          if (!capability.audioPermission &&
              !capability.googlePhoneStorageRestricted)
            TextButton(
              onPressed: () async {
                final status = await MobileSimCallService.requestPermissions();
                if (ctx.mounted) Navigator.pop(ctx);
                if (status.readMediaAudio) _showRecordingCapability();
              },
              child: const Text('Grant audio access'),
            ),
          FutureBuilder<bool>(
            future: RecordingConsentService.hasConsent(_employeeKey),
            builder: (context, snapshot) {
              if (snapshot.data != true) return const SizedBox.shrink();
              return TextButton(
                onPressed: () async {
                  await RecordingConsentService.revoke(_employeeKey);
                  if (ctx.mounted) Navigator.pop(ctx);
                },
                child: const Text('Revoke consent'),
              );
            },
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Close'),
          ),
        ],
      ),
    );
    if (mounted) await _refreshRecordingSetup();
  }

  Widget _compatibilityBanner(RecordingCompatibilityStatus status) {
    late final Color color;
    late final Color background;
    switch (status) {
      case RecordingCompatibilityStatus.automaticRecordingSupported:
      case RecordingCompatibilityStatus.recordingDetected:
        color = AppColors.success;
        background = AppColors.successLight;
        break;
      case RecordingCompatibilityStatus.googlePhoneStorageRestricted:
        color = AppColors.warning;
        background = AppColors.warningLight;
        break;
      case RecordingCompatibilityStatus.uploadPending:
      case RecordingCompatibilityStatus.recordingSynchronized:
        color = AppColors.primary;
        background = AppColors.primaryLight;
        break;
      case RecordingCompatibilityStatus.automaticRecordingNotSupported:
        color = AppColors.danger;
        background = AppColors.dangerLight;
        break;
    }
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      decoration: BoxDecoration(
        color: background,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Row(
        children: [
          Icon(Icons.info_outline_rounded, size: 16, color: color),
          const SizedBox(width: 6),
          Expanded(
            child: Text(
              status.label,
              style: TextStyle(
                fontSize: 12.5,
                fontWeight: FontWeight.w700,
                color: color,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _capabilityRow(String label, String value) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 110,
            child: Text(
              label,
              style: const TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w600,
                color: AppColors.textMuted,
              ),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: const TextStyle(fontSize: 12, height: 1.3),
            ),
          ),
        ],
      ),
    );
  }

  void _callNumber(String phone, {int? leadId, String? contactName}) {
    DooctiCallService.makeCall(
      context,
      phone: phone,
      leadId: leadId,
      contactName: contactName,
    );
  }

  void _showLogManualCallDialog() {
    final phoneController = TextEditingController();
    final durationController = TextEditingController(text: '60');
    final notesController = TextEditingController();
    String callStatus = 'ANSWERED';
    bool isSubmitting = false;

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) {
          return Padding(
            padding: EdgeInsets.only(
              bottom: MediaQuery.of(ctx).viewInsets.bottom,
            ),
            child: Container(
              decoration: const BoxDecoration(
                color: AppColors.card,
                borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
              ),
              padding: const EdgeInsets.all(20),
              child: SafeArea(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Center(
                      child: Container(
                        width: 40,
                        height: 4,
                        decoration: BoxDecoration(
                          color: AppColors.border,
                          borderRadius: BorderRadius.circular(2),
                        ),
                      ),
                    ),
                    const SizedBox(height: 16),
                    const Text(
                      'Log Phone Call into CRM',
                      style: TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w700,
                        color: AppColors.textMain,
                      ),
                    ),
                    const SizedBox(height: 14),
                    WacrmTextField(
                      controller: phoneController,
                      label: 'Client Phone Number *',
                      hintText: 'e.g. 9876543210',
                      keyboardType: TextInputType.phone,
                      prefixIcon: Icons.phone_outlined,
                    ),
                    const SizedBox(height: 12),
                    Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              const Text(
                                'Call Status',
                                style: TextStyle(
                                  fontSize: 13,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                              const SizedBox(height: 6),
                              DropdownButtonFormField<String>(
                                value: callStatus,
                                items:
                                    [
                                      'ANSWERED',
                                      'MISSED',
                                      'BUSY',
                                      'NO_ANSWER',
                                    ].map((s) {
                                      return DropdownMenuItem(
                                        value: s,
                                        child: Text(s),
                                      );
                                    }).toList(),
                                onChanged: (val) {
                                  if (val != null)
                                    setModalState(() => callStatus = val);
                                },
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: WacrmTextField(
                            controller: durationController,
                            label: 'Duration (Seconds)',
                            keyboardType: TextInputType.number,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 12),
                    WacrmTextField(
                      controller: notesController,
                      label: 'Call Discussion Summary',
                      hintText:
                          'Discussed client requirements, scheduled demo...',
                      maxLines: 2,
                    ),
                    const SizedBox(height: 20),
                    WacrmButton(
                      text: 'Save Call Log',
                      isLoading: isSubmitting,
                      icon: Icons.check_rounded,
                      onPressed: () async {
                        if (phoneController.text.trim().isEmpty) return;

                        setModalState(() => isSubmitting = true);
                        final success = await context
                            .read<CallsProvider>()
                            .logManualCall(
                              customerNumber: phoneController.text.trim(),
                              callStatus: callStatus,
                              durationSeconds:
                                  int.tryParse(durationController.text) ?? 60,
                              notes: notesController.text.trim(),
                            );
                        setModalState(() => isSubmitting = false);

                        if (context.mounted && success) {
                          Navigator.pop(ctx);
                        }
                      },
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _callSourceBadge(CallLogModel call) {
    final isMobile = call.isMobile;
    return WacrmBadge(
      label: isMobile ? 'MOBILE' : 'DOOCTI',
      icon: isMobile ? Icons.smartphone_rounded : Icons.cloud_rounded,
      backgroundColor: isMobile
          ? const Color(0xFFECFDF5)
          : const Color(0xFFEFF6FF),
      textColor: isMobile ? const Color(0xFF047857) : const Color(0xFF1D4ED8),
      fontSize: 9.5,
    );
  }

  Widget _recordingAction({
    required IconData icon,
    required String label,
    required VoidCallback onTap,
  }) {
    return InkWell(
      borderRadius: BorderRadius.circular(20),
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: const Color(0xFFECFDF5),
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: const Color(0xFFD1FAE5)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, size: 14, color: const Color(0xFF059669)),
            const SizedBox(width: 4),
            Text(
              label,
              style: const TextStyle(
                fontSize: 10.5,
                fontWeight: FontWeight.w700,
                color: Color(0xFF047857),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _recordingSetupBanner(int pending) {
    final capability = _recordingCapability;
    if (capability == null ||
        pending <= 0 ||
        capability.googlePhoneStorageRestricted) {
      return const SizedBox.shrink();
    }
    final needsFolder = _needsRecordingFolderSetup(capability);
    final batteryRestricted = !capability.batteryOptimizationIgnored;
    if (!needsFolder && !batteryRestricted) return const SizedBox.shrink();

    final callsLabel = pending == 1
        ? '1 pending call'
        : '$pending pending calls';
    final message = needsFolder
        ? capability.recordingsFolderNeedsReselection
              ? 'Recordings folder access expired. Re-authorize it once to '
                    'sync $callsLabel automatically.'
              : 'Automatic recording needs one-time folder access. Choose the '
                    'folder where this phone saves call recordings to sync '
                    '$callsLabel.'
        : 'Battery optimization is on and may delay automatic uploads for '
              '$callsLabel.';
    final actionLabel = needsFolder
        ? capability.recordingsFolderNeedsReselection
              ? 'Re-authorize'
              : 'Choose folder'
        : 'Battery settings';
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: AppColors.warningLight,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: AppColors.warning.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          Icon(
            needsFolder
                ? Icons.folder_special_rounded
                : Icons.battery_alert_rounded,
            color: AppColors.warning,
            size: 20,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              message,
              style: const TextStyle(
                fontSize: 12,
                height: 1.35,
                color: AppColors.textMain,
              ),
            ),
          ),
          const SizedBox(width: 8),
          _recordingSetupBusy && needsFolder
              ? const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : TextButton(
                  onPressed: () async {
                    if (needsFolder) {
                      await _openRecordingFolderSetup();
                    } else {
                      await MobileSimCallService.openBatteryOptimizationSettings();
                      if (mounted) await _refreshRecordingSetup();
                    }
                  },
                  child: Text(actionLabel),
                ),
        ],
      ),
    );
  }

  Widget _callLogPermissionBanner() {
    final status = _permissionStatus;
    if (status == null || status.readCallLog) return const SizedBox.shrink();
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: AppColors.dangerLight,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: AppColors.danger.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          const Icon(
            Icons.phone_disabled_rounded,
            color: AppColors.danger,
            size: 20,
          ),
          const SizedBox(width: 10),
          const Expanded(
            child: Text(
              'Call-log permission is off. Incoming and outgoing device calls '
              'cannot be synchronized until call-log access is allowed.',
              style: TextStyle(fontSize: 12, color: AppColors.textMain),
            ),
          ),
          const SizedBox(width: 8),
          _permissionBusy
              ? const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : TextButton(
                  onPressed: _requestCallLogPermission,
                  child: const Text('Allow'),
                ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final provider = context.watch<CallsProvider>();
    final calls = provider.calls;
    final pendingRecordingCount = _pendingMobileRecordingCount(calls);

    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: const Text('Call Logs & Telephony'),
        actions: [
          IconButton(
            tooltip: 'Recording support on this device',
            icon: const Icon(Icons.verified_user_outlined),
            onPressed: _showRecordingCapability,
          ),
          IconButton(
            tooltip: 'Dial pad',
            icon: const Icon(Icons.dialpad_rounded),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const DialerScreen()),
            ),
          ),
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: () {
              _refreshCallLogPermission();
              provider.fetchCalls();
              _refreshRecordingSetup(offerSetup: true);
            },
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        backgroundColor: AppColors.primary,
        foregroundColor: AppColors.white,
        icon: const Icon(Icons.add_call),
        label: const Text(
          'Log Call',
          style: TextStyle(fontWeight: FontWeight.w700),
        ),
        onPressed: _showLogManualCallDialog,
      ),
      body: Column(
        children: [
          _callLogPermissionBanner(),
          _recordingSetupBanner(pendingRecordingCount),
          Expanded(
            child: provider.isLoading && calls.isEmpty
                ? const LoadingIndicator(message: 'Loading call records...')
                : provider.errorMessage != null && calls.isEmpty
                ? ErrorView(
                    message: provider.errorMessage!,
                    onRetry: () => provider.fetchCalls(),
                  )
                : calls.isEmpty
                ? EmptyState(
                    title: 'No Call Logs Found',
                    subtitle: 'Calls via DooCTI, mobile SIM or manual phone calls will be logged here.',
                    pingoPose: PingoPoses.inspect,
                    actionLabel: 'Log Call',
                    onAction: _showLogManualCallDialog,
                  )
                : RefreshIndicator(
                    color: AppColors.primary,
                    onRefresh: () => provider.fetchCalls(showLoading: false),
                    child: ListView.separated(
                      padding: const EdgeInsets.fromLTRB(16, 16, 16, 80),
                      itemCount: calls.length,
                      separatorBuilder: (_, __) => const SizedBox(height: 10),
                      itemBuilder: (context, index) {
                        final call = calls[index];
                        final isAnswered =
                            call.callStatus == 'ANSWERED' ||
                            call.callStatus == 'COMPLETED';

                        return WacrmCard(
                          padding: const EdgeInsets.all(14),
                          child: Row(
                            children: [
                              Container(
                                padding: const EdgeInsets.all(10),
                                decoration: BoxDecoration(
                                  color: isAnswered
                                      ? AppColors.successLight
                                      : AppColors.dangerLight,
                                  borderRadius: BorderRadius.circular(10),
                                ),
                                child: Icon(
                                  call.callType == 'INBOUND'
                                      ? Icons.call_received_rounded
                                      : Icons.call_made_rounded,
                                  color: isAnswered
                                      ? AppColors.success
                                      : AppColors.danger,
                                  size: 20,
                                ),
                              ),
                              const SizedBox(width: 12),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Row(
                                      children: [
                                        Expanded(
                                          child: Text(
                                            call.leadName ??
                                                call.customerNumber,
                                            style: const TextStyle(
                                              fontSize: 14,
                                              fontWeight: FontWeight.w700,
                                              color: AppColors.textMain,
                                            ),
                                          ),
                                        ),
                                        _callSourceBadge(call),
                                        const SizedBox(width: 6),
                                        WacrmBadge.status(call.callStatus),
                                      ],
                                    ),
                                    const SizedBox(height: 3),
                                    Text(
                                      '${call.customerNumber} • ${call.formattedDuration}',
                                      style: const TextStyle(
                                        fontSize: 12,
                                        color: AppColors.textMuted,
                                      ),
                                    ),
                                    const SizedBox(height: 2),
                                    Text(
                                      DateFormatter.formatDateTime(
                                        call.createdAt,
                                      ),
                                      style: const TextStyle(
                                        fontSize: 11,
                                        color: AppColors.textLight,
                                      ),
                                    ),
                                    if (call.isMobile) ...[
                                      const SizedBox(height: 4),
                                      Row(
                                        children: [
                                          const Icon(
                                            Icons.sim_card_rounded,
                                            size: 11,
                                            color: Color(0xFF059669),
                                          ),
                                          const SizedBox(width: 4),
                                          Flexible(
                                            child: Text(
                                              '${call.simLabel ?? 'Mobile SIM'}'
                                              ' • ${call.recordingStatusLabel}',
                                              maxLines: 1,
                                              overflow: TextOverflow.ellipsis,
                                              style: const TextStyle(
                                                fontSize: 10.5,
                                                fontWeight: FontWeight.w600,
                                                color: Color(0xFF059669),
                                              ),
                                            ),
                                          ),
                                        ],
                                      ),
                                      if (!call.isRecordingAvailable &&
                                          call
                                              .recordingStatusDetailLabel
                                              .isNotEmpty) ...[
                                        const SizedBox(height: 2),
                                        Text(
                                          call.recordingStatusDetailLabel,
                                          maxLines: 2,
                                          overflow: TextOverflow.ellipsis,
                                          style: TextStyle(
                                            fontSize: 10.5,
                                            height: 1.3,
                                            color:
                                                call.recordingSyncStatus ==
                                                    RecordingSyncStatus
                                                        .uploadFailed
                                                ? const Color(0xFFB91C1C)
                                                : const Color(0xFFB45309),
                                          ),
                                        ),
                                      ],
                                      const SizedBox(height: 6),
                                      Wrap(
                                        spacing: 8,
                                        runSpacing: 4,
                                        children: [
                                          if (call.hasRecording)
                                            _recordingAction(
                                              icon: Icons.play_arrow_rounded,
                                              label: 'Play',
                                              onTap: () =>
                                                  MobileRecordingService.play(
                                                    context,
                                                    url: call.recordingUrl,
                                                  ),
                                            ),
                                          _recordingAction(
                                            icon: call.hasRecording
                                                ? Icons.swap_horiz_rounded
                                                : Icons.upload_file_rounded,
                                            label: call.hasRecording
                                                ? 'Replace'
                                                : 'Import recording',
                                            onTap: () => _attachRecording(call),
                                          ),
                                          if (!call.hasRecording)
                                            _recordingAction(
                                              icon: Icons.help_outline_rounded,
                                              label: 'Why?',
                                              onTap: _showRecordingCapability,
                                            ),
                                        ],
                                      ),
                                    ],
                                  ],
                                ),
                              ),
                              IconButton(
                                icon: const Icon(
                                  Icons.phone_rounded,
                                  color: AppColors.primary,
                                  size: 20,
                                ),
                                onPressed: () => _callNumber(
                                  call.customerNumber,
                                  leadId: call.leadId,
                                  contactName: call.leadName,
                                ),
                              ),
                            ],
                          ),
                        );
                      },
                    ),
                  ),
          ),
        ],
      ),
    );
  }
}
