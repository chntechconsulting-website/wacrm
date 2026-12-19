import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/services/automatic_call_sync_service.dart';
import '../../core/services/device_call_log_sync_service.dart';
import '../../core/services/mobile_remote_call_service.dart';
import '../../core/services/mobile_sim_call_service.dart';
import '../../core/services/recording_upload_service.dart';
import '../../core/widgets/wacrm_drawer.dart';
import '../../core/widgets/wacrm_wave_nav_bar.dart';
import '../auth/presentation/profile_screen.dart';
import '../auth/providers/auth_provider.dart';
import '../calls/presentation/call_logs_screen.dart';
import '../calls/providers/calls_provider.dart';
import '../dashboard/presentation/admin_dashboard_screen.dart';
import '../dashboard/presentation/dashboard_screen.dart';
import '../followups/presentation/followups_list_screen.dart';
import '../followups/providers/followups_provider.dart';
import '../leads/data/leads_repository.dart';
import '../leads/presentation/lead_create_edit_screen.dart';
import '../leads/presentation/lead_detail_screen.dart';
import '../leads/presentation/leads_list_screen.dart';
import '../notifications/data/notifications_repository.dart';
import '../notifications/models/lead_assignment_popup_model.dart';
import '../notifications/presentation/lead_assignment_popup_dialog.dart';
import '../notifications/providers/notifications_provider.dart';
import '../settings/presentation/remote_calling_settings_screen.dart';
import '../settings/presentation/settings_screen.dart';
import '../support/presentation/support_customers_screen.dart';
import '../support/presentation/support_backup_screen.dart';
import '../support/presentation/support_dashboard_screen.dart';
import '../support/presentation/support_dialogs.dart';
import '../support/presentation/support_followups_screen.dart';
import '../support/presentation/support_manager_dashboard_screen.dart';
import '../support/providers/support_customers_provider.dart';

class MainNavigationShell extends StatefulWidget {
  const MainNavigationShell({super.key});

  static MainNavigationShellState? of(BuildContext context) {
    return context.findAncestorStateOfType<MainNavigationShellState>();
  }

  @override
  State<MainNavigationShell> createState() => MainNavigationShellState();
}

class MainNavigationShellState extends State<MainNavigationShell>
    with WidgetsBindingObserver {
  static const Duration _leadPopupPollInterval = Duration(seconds: 15);

  final NotificationsRepository _notificationsRepository =
      NotificationsRepository();
  final LeadsRepository _leadsRepository = LeadsRepository();

  int _currentIndex = 0;
  Timer? _leadPopupTimer;
  bool _checkingLeadPopup = false;
  bool _showingLeadPopup = false;
  bool _isAppResumed = true;
  bool _showingRemoteConsentDialog = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      context.read<NotificationsProvider>().fetchNotifications();
      unawaited(_initializeShellServices());
    });
  }

  Future<void> _initializeShellServices() async {
    _attachMobileSimCallSync();
    await _attachRemoteCalling();
    if (!mounted) return;
    await _runDeviceSync();
    if (!mounted) return;
    _startLeadPopupPolling();
  }

  @override
  void dispose() {
    _leadPopupTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    unawaited(MobileRemoteCallService.instance.detach());
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final resumed = state == AppLifecycleState.resumed;
    _isAppResumed = resumed;
    if (!resumed) {
      if (state == AppLifecycleState.paused ||
          state == AppLifecycleState.hidden ||
          state == AppLifecycleState.detached) {
        unawaited(MobileRemoteCallService.instance.pause());
      }
      return;
    }
    unawaited(_handleRemoteCallingResume());
    context.read<NotificationsProvider>().fetchNotifications(
      showLoading: false,
    );
    _checkLeadAssignmentPopup();
  }

  Future<void> _handleRemoteCallingResume() async {
    await MobileRemoteCallService.instance.resume();
    if (!mounted) return;
    await _runDeviceSync();
  }

  Future<void> _attachRemoteCalling() async {
    if (!mounted) return;
    final user = context.read<AuthProvider>().currentUser;
    if (user == null) return;
    final service = MobileRemoteCallService.instance;
    final consent = await service.attach(user);
    if (!mounted) return;
    await service.resume();
    if (!mounted) return;
    if (consent == RemoteCallConsent.none) {
      unawaited(_promptRemoteCallConsent());
    }
  }

  Future<void> _promptRemoteCallConsent() async {
    if (!mounted || _showingRemoteConsentDialog) return;
    if (MobileRemoteCallService.instance.consent != RemoteCallConsent.none) {
      return;
    }
    _showingRemoteConsentDialog = true;
    final action = await showDialog<String>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
        title: const Row(
          children: [
            Icon(Icons.phone_forwarded_rounded, color: Color(0xFF2563EB)),
            SizedBox(width: 10),
            Expanded(
              child: Text(
                'Allow Web CRM calls on this phone?',
                style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
              ),
            ),
          ],
        ),
        content: const SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'When you choose “Call via Mobile SIM” in the web CRM, this '
                'phone can receive the call request and place the call through '
                'your verified Office SIM. A personal SIM is never used.',
                style: TextStyle(fontSize: 12.5, height: 1.45),
              ),
              SizedBox(height: 10),
              Text(
                'To do this, WACRM needs Android permissions for phone calling, '
                'phone state/SIM info, call log (to confirm real call duration), '
                'and notifications. If the phone is locked or the app is in the '
                'background, WACRM shows a Tap to Call notification instead of '
                'dialling automatically.',
                style: TextStyle(
                  fontSize: 12,
                  height: 1.45,
                  color: Color(0xFF64748B),
                ),
              ),
              SizedBox(height: 10),
              Text(
                'You can disable remote calling at any time in Settings → '
                'Remote Calling. Logging out unregisters this device.',
                style: TextStyle(
                  fontSize: 11.5,
                  height: 1.45,
                  color: Color(0xFF64748B),
                ),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, 'later'),
            child: const Text('Not now'),
          ),
          ElevatedButton(
            onPressed: () => Navigator.pop(ctx, 'enable'),
            child: const Text('Agree & enable'),
          ),
        ],
      ),
    );
    _showingRemoteConsentDialog = false;
    if (!mounted) return;
    if (action == 'enable') {
      final ok = await MobileRemoteCallService.instance.enableRemoteCalling();
      if (!mounted) return;
      if (!ok) {
        final error =
            MobileRemoteCallService.instance.lastError ??
            'Remote calling could not be enabled.';
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(error),
            backgroundColor: const Color(0xFFE5252A),
            duration: const Duration(seconds: 5),
            action: SnackBarAction(
              label: 'Settings',
              textColor: Colors.white,
              onPressed: _openRemoteCallingSettings,
            ),
          ),
        );
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              'Remote calling is enabled. This phone can now receive web CRM calls.',
            ),
            backgroundColor: Color(0xFF10B981),
            duration: Duration(seconds: 4),
          ),
        );
      }
    } else {
      await MobileRemoteCallService.instance.declineConsent();
    }
  }

  void _openRemoteCallingSettings() {
    if (!mounted) return;
    Navigator.push(
      context,
      MaterialPageRoute(builder: (_) => const RemoteCallingSettingsScreen()),
    );
  }

  /// Polls for assignment popups while the shell is visible. The backend
  /// atomically claims each notification, so polling (or a resume after being
  /// offline) can never show the same assignment twice.
  void _startLeadPopupPolling() {
    _leadPopupTimer?.cancel();
    _leadPopupTimer = Timer.periodic(
      _leadPopupPollInterval,
      (_) => _checkLeadAssignmentPopup(),
    );
    _checkLeadAssignmentPopup();
  }

  Future<void> _checkLeadAssignmentPopup() async {
    if (!mounted || _checkingLeadPopup || _showingLeadPopup || !_isAppResumed) {
      return;
    }
    if (context.read<AuthProvider>().currentUser == null) return;

    _checkingLeadPopup = true;
    try {
      while (mounted && _isAppResumed) {
        // Claim only while the main shell is the top route, so a notification
        // is not popped over a screen or dialog the user is working in.
        final route = ModalRoute.of(context);
        if (route != null && !route.isCurrent) return;

        LeadAssignmentPopupModel? claimed;
        try {
          claimed = await _notificationsRepository
              .claimNextLeadAssignmentPopup();
        } catch (_) {
          // Network hiccup; the queue stays intact and the timer retries.
          return;
        }
        if (!mounted || !_isAppResumed) return;
        if (claimed == null) return;

        final popup = claimed;
        _showingLeadPopup = true;
        // Keep the Notification Center badge current without delaying the
        // popup; the notification itself stays unread until the user opens it.
        unawaited(
          context.read<NotificationsProvider>().fetchNotifications(
            showLoading: false,
          ),
        );

        final action = await showDialog<String>(
          context: context,
          barrierDismissible: false,
          builder: (_) => LeadAssignmentPopupDialog(popup: popup),
        );
        _showingLeadPopup = false;
        if (!mounted) return;

        if (action == 'view') {
          await _openAssignedLead(popup.leadId);
          if (!mounted) return;
        }
      }
    } finally {
      _checkingLeadPopup = false;
    }
  }

  Future<void> _openAssignedLead(int? leadId) async {
    if (leadId == null) return;
    try {
      final lead = await _leadsRepository.getLeadById(leadId);
      if (!mounted) return;
      await Navigator.of(context).push(
        MaterialPageRoute(builder: (_) => LeadDetailScreen(lead: lead)),
      );
    } catch (_) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Could not open the assigned lead. Please try again from Leads.',
          ),
          backgroundColor: Color(0xFFE5252A),
        ),
      );
    }
  }

  /// The live result always syncs first; only then may native history run, so
  /// the same call cannot be logged twice.
  Future<void> _runDeviceSync() async {
    await _recoverPendingMobileSimCall();
    await _syncDeviceCallHistory();
    await _repairMobileCallDirections();
  }

  Future<void> _syncDeviceCallHistory() async {
    if (!mounted || !DeviceCallLogSyncService.isSupported) return;
    final user = context.read<AuthProvider>().currentUser;
    try {
      await DeviceCallLogSyncService.sync(
        context.read<CallsProvider>(),
        employeeKey: user?.id.toString() ?? 'default',
      );
    } catch (_) {
      // Optional sync; never disturb the UI when the OS denies access.
    }
  }

  void _attachMobileSimCallSync() {
    if (!mounted) return;
    MobileSimCallService.attach(onCallEnded: _syncMobileSimCall);
  }

  /// One-time, evidence-only correction of historical directions. A row is
  /// re-sent only when this device previously synced it and the rebuilt
  /// direction comes from Android's own CallLog.Calls.TYPE.
  Future<void> _repairMobileCallDirections() async {
    if (!mounted || !DeviceCallLogSyncService.isSupported) return;
    final user = context.read<AuthProvider>().currentUser;
    try {
      await DeviceCallLogSyncService.repairHistoricalDirections(
        context.read<CallsProvider>(),
        employeeKey: user?.id.toString() ?? 'default',
      );
    } catch (_) {
      // Optional repair; never disturb the UI when the OS denies access.
    }
  }

  Future<void> _recoverPendingMobileSimCall() async {
    if (!mounted || !MobileSimCallService.isSupported) return;
    try {
      final result = await MobileSimCallService.consumePendingResult();
      if (result != null) {
        await _syncMobileSimCall(result);
      }
    } catch (_) {
      // Native channel unavailable (for example hot restart); retry on resume.
    }
  }

  String get _employeeKey =>
      context.read<AuthProvider>().currentUser?.id.toString() ?? 'default';

  Future<void> _syncMobileSimCall(MobileSimCallResult result) async {
    if (!mounted) return;
    if (result.isRemote) {
      await _syncRemoteMobileSimCall(result);
      return;
    }
    final callsProvider = context.read<CallsProvider>();
    final synced = await MobileSimCallService.syncResult(
      result,
      callsProvider,
      employeeKey: _employeeKey,
    );
    if (!mounted) return;
    if (synced) {
      // The call row now exists and the recording task was persisted. Try the
      // OEM file immediately; if the dialer has not finalized/indexed it yet,
      // the durable queue keeps the task and WorkManager retries it.
      final recordingResult = await RecordingUploadService.processQueue(
        employeeKey: _employeeKey,
        callsProvider: callsProvider,
      );
      if (recordingResult.retryablePending > 0) {
        await AutomaticCallSyncService.scheduleOneOffSync();
      }
    }
    if (!mounted) return;

    final contact = (result.contactName?.trim().isNotEmpty ?? false)
        ? result.contactName!.trim()
        : result.customerPhone;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          synced
              ? 'Call with $contact saved to CRM Call Logs (${result.durationSeconds}s).'
              : 'Call ended, but CRM sync failed. It will retry when the app resumes.',
        ),
        backgroundColor: synced
            ? const Color(0xFF10B981)
            : const Color(0xFFE5252A),
        duration: const Duration(seconds: 3),
      ),
    );
  }

  Future<void> _syncRemoteMobileSimCall(MobileSimCallResult result) async {
    if (!mounted) return;
    final callsProvider = context.read<CallsProvider>();
    final employeeKey = _employeeKey;
    final outcome = await MobileRemoteCallService.instance
        .handleNativeCallResult(result, employeeKey: employeeKey);
    if (!mounted) return;
    if (outcome.synced) {
      try {
        await callsProvider.fetchCalls(showLoading: false);
      } catch (_) {
        // The result is already finalized server-side; list refresh is best-effort.
      }
      if (!mounted) return;
      try {
        final recordingResult = await RecordingUploadService.processQueue(
          employeeKey: employeeKey,
          callsProvider: callsProvider,
        );
        if (recordingResult.retryablePending > 0) {
          await AutomaticCallSyncService.scheduleOneOffSync();
        }
      } catch (_) {
        // Durable recording queue retries on the next resume/sync.
      }
    }
    if (!mounted) return;
    final contact = (outcome.contactName?.trim().isNotEmpty ?? false)
        ? outcome.contactName!.trim()
        : result.customerPhone;
    final failureDetail = (outcome.message ?? '').trim();
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          outcome.synced
              ? outcome.durationSeconds > 0
                    ? 'Remote call with $contact saved to CRM Call Logs (${outcome.durationSeconds}s).'
                    : 'Remote call with $contact ended and saved to CRM Call Logs.'
              : failureDetail.isNotEmpty
              ? 'Remote call ended, but CRM sync failed: $failureDetail'
              : 'Remote call ended, but CRM sync failed. It will retry when the app resumes.',
        ),
        backgroundColor: outcome.synced
            ? const Color(0xFF10B981)
            : const Color(0xFFE5252A),
        duration: const Duration(seconds: 3),
      ),
    );
  }

  void navigateToTab(int index) {
    if (mounted) {
      setState(() => _currentIndex = index);
    }
  }

  void _navigateToTab(int index) => navigateToTab(index);

  @override
  Widget build(BuildContext context) {
    final user = context.watch<AuthProvider>().currentUser;
    final isSupport = user?.isSupportWorkspace == true;
    final isSupportManager = user?.isSupportManagerWorkspace == true;
    final isAdmin = user?.isAdmin == true;

    // Role-specific workspace:
    // Admin  (Admin Dashboard, Leads, Calls, Settings)
    // Sales  (Home, Leads, Calls, Settings)
    // Support (Home, Customers, Follow-ups, Settings)
    final List<Widget> screens = isSupport
        ? [
            if (isSupportManager)
              SupportManagerDashboardScreen(
                onNavigateToCustomers: () => _navigateToTab(1),
                onNavigateToFollowups: () => _navigateToTab(2),
                onNavigateToBackup: () => Navigator.push(
                  context,
                  MaterialPageRoute(
                    builder: (_) => const SupportBackupScreen(),
                  ),
                ),
                onNavigateToCalls: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const CallLogsScreen()),
                ),
                onNavigateToProfile: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const ProfileScreen()),
                ),
              )
            else
              SupportDashboardScreen(
                onNavigateToCustomers: () => _navigateToTab(1),
                onNavigateToFollowups: () => _navigateToTab(2),
                onNavigateToCalls: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const CallLogsScreen()),
                ),
                onNavigateToProfile: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const ProfileScreen()),
                ),
              ),
            const SupportCustomersScreen(),
            const SupportFollowupsScreen(),
            const SettingsScreen(),
          ]
        : [
            if (isAdmin)
              AdminDashboardScreen(
                onNavigateToLeads: () => _navigateToTab(1),
                onNavigateToProfile: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const ProfileScreen()),
                ),
              )
            else
              DashboardScreen(
                onNavigateToLeads: () => _navigateToTab(1),
                onNavigateToFollowups: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const FollowupsListScreen()),
                ),
                onNavigateToCalls: () => _navigateToTab(2),
                onNavigateToProfile: () => Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const ProfileScreen()),
                ),
              ),
            const LeadsListScreen(),
            const CallLogsScreen(),
            const SettingsScreen(),
          ];

    return Scaffold(
      drawer: WacrmDrawer(currentTabIndex: _currentIndex),
      body: IndexedStack(
        index: _currentIndex.clamp(0, screens.length - 1),
        children: screens,
      ),
      bottomNavigationBar: WacrmWaveNavBar(
        currentIndex: _currentIndex,
        onTap: (idx) => _navigateToTab(idx),
        secondLabel: isSupport ? 'Customers' : 'Leads',
        thirdLabel: isSupport ? 'Follow-ups' : 'Calls',
        secondIcon: isSupport
            ? Icons.business_rounded
            : Icons.people_alt_rounded,
        thirdIcon: isSupport ? Icons.alarm_rounded : Icons.phone_rounded,
        centerIcon: isSupport
            ? Icons.event_available_rounded
            : Icons.add_rounded,
        centerTooltip: isSupport ? 'Schedule Support Follow-up' : 'Create Lead',
        showCenterAction: isSupport
            ? (user?.canCreateSupportFollowup ?? false)
            : true,
        onAdd: () async {
          if (!isSupport) {
            Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const LeadCreateEditScreen()),
            );
            return;
          }
          final supportProvider = context.read<SupportCustomersProvider>();
          final followupsProvider = context.read<FollowupsProvider>();
          final saved = await SupportFollowupSheet.show(
            context,
            customers: supportProvider.customers,
          );
          if (!mounted || saved != true) return;
          await followupsProvider.fetchFollowups(showLoading: false);
        },
      ),
    );
  }
}
