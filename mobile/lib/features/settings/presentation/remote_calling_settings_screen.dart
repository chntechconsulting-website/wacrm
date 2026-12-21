import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../../core/constants/app_colors.dart';
import '../../../core/services/mobile_remote_call_service.dart';
import '../../../core/widgets/wacrm_button.dart';
import '../../auth/providers/auth_provider.dart';
import 'office_sim_setup_screen.dart';

/// Lets an employee enable, verify and troubleshoot Web -> Mobile SIM calling.
///
/// The screen reuses the registered Office SIM and existing Android call-log /
/// recording pipeline. It never asks for a personal SIM.
class RemoteCallingSettingsScreen extends StatefulWidget {
  const RemoteCallingSettingsScreen({super.key});

  @override
  State<RemoteCallingSettingsScreen> createState() =>
      _RemoteCallingSettingsScreenState();
}

class _RemoteCallingSettingsScreenState
    extends State<RemoteCallingSettingsScreen>
    with WidgetsBindingObserver {
  bool _working = false;
  String? _notice;

  bool get _isAndroid => !kIsWeb && Platform.isAndroid;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      MobileRemoteCallService.instance.refreshForSettings();
    });
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      MobileRemoteCallService.instance.refreshForSettings();
    }
  }

  Future<void> _run(Future<void> Function() action) async {
    if (_working) return;
    setState(() {
      _working = true;
      _notice = null;
    });
    try {
      await action();
    } finally {
      if (mounted) setState(() => _working = false);
    }
  }

  Future<void> _enable() async {
    await _run(() async {
      final ok = await MobileRemoteCallService.instance.enableRemoteCalling();
      if (!mounted) return;
      if (ok) {
        setState(() {
          _notice =
              'Remote calling is enabled. Keep WACRM installed, signed in and '
              'allowed to run in the background on this phone.';
        });
      }
    });
  }

  Future<void> _reRegister() async {
    await _run(() async {
      final ok = await MobileRemoteCallService.instance.reRegisterDevice();
      if (!mounted) return;
      if (ok) {
        setState(() {
          _notice = 'Device registration refreshed with the CRM server.';
        });
      }
    });
  }

  Future<void> _disable() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Disable remote calling?'),
        content: const Text(
          'This phone will stop receiving call requests from the web CRM. '
          'Pending requests are cancelled. Existing call history is not deleted.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Disable'),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    await _run(() async {
      await MobileRemoteCallService.instance.disableRemoteCalling();
      if (!mounted) return;
      setState(() {
        _notice = 'Remote calling is disabled on this device.';
      });
    });
  }

  Future<void> _requestPermissions() async {
    await _run(() async {
      await MobileRemoteCallService.instance.requestRequiredPermissions();
      if (!mounted) return;
      final missing =
          MobileRemoteCallService.instance.permissions?.missingRemoteRequired ??
          const <String>[];
      setState(() {
        _notice = missing.isEmpty
            ? 'All required Android permissions are granted.'
            : 'Still missing: ${missing.join(', ')}. You can also allow them '
                  'from Android app settings.';
      });
    });
  }

  Future<void> _openOfficeSim() async {
    await Navigator.push(
      context,
      MaterialPageRoute(builder: (_) => const OfficeSimSetupScreen()),
    );
    if (!mounted) return;
    await MobileRemoteCallService.instance.refreshForSettings();
  }

  @override
  Widget build(BuildContext context) {
    final service = context.watch<MobileRemoteCallService>();
    final user = context.watch<AuthProvider>().currentUser;
    if (user == null) {
      return const Scaffold(body: Center(child: CircularProgressIndicator()));
    }

    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        backgroundColor: Colors.white,
        elevation: 0,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back_rounded, color: AppColors.navy),
          onPressed: () => Navigator.pop(context),
        ),
        title: const Text(
          'Remote Calling',
          style: TextStyle(
            fontSize: 17,
            fontWeight: FontWeight.w800,
            color: AppColors.textMain,
          ),
        ),
        centerTitle: false,
      ),
      body: RefreshIndicator(
        onRefresh: service.refreshForSettings,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(16, 16, 16, 40),
          children: [
            _buildIntro(),
            const SizedBox(height: 16),
            if (!_isAndroid) _buildMessage(
              'Remote calling is available in the Android app only.',
              AppColors.warning,
            ),
            if (_notice != null) ...[
              _buildMessage(_notice!, AppColors.info),
              const SizedBox(height: 10),
            ],
            if (service.lastError != null) ...[
              _buildMessage(service.lastError!, AppColors.danger),
              const SizedBox(height: 10),
            ],
            if (service.statusMessage != null) ...[
              _buildMessage(service.statusMessage!, AppColors.info),
              const SizedBox(height: 10),
            ],
            _buildStatusCard(service, user.name),
            const SizedBox(height: 14),
            if (service.backgroundPollingSupported && service.pollingDeliveryMode)
              _buildPollingCard(service),
            if (!service.backgroundPollingSupported &&
                (service.fcmAvailable == false || !service.tokenPresent))
              _buildFirebaseWarning(service),
            if (_isAndroid && !service.permissionReady)
              _buildPermissionCard(service),
            if (_isAndroid) _buildOfficeSimCard(service),
            if (_isAndroid && !service.batteryOptimizationIgnored)
              _buildBatteryCard(service),
            if (_isAndroid) _buildBackgroundCard(service),
            const SizedBox(height: 16),
            if (service.consentGranted)
              WacrmButton(
                text: service.isRegistered
                    ? 'Refresh device registration'
                    : 'Register this device',
                icon: Icons.refresh_rounded,
                isLoading: _working || service.isBusy,
                onPressed: (_working || service.isBusy)
                    ? null
                    : (service.isRegistered ? _reRegister : _enable),
              )
            else
              WacrmButton(
                text: 'Enable remote calling',
                icon: Icons.phone_forwarded_rounded,
                isLoading: _working || service.isBusy,
                onPressed: (_working || service.isBusy) ? null : _enable,
              ),
            const SizedBox(height: 10),
            if (service.consentGranted) ...[
              OutlinedButton.icon(
                onPressed: (_working || service.isBusy)
                    ? null
                    : _requestPermissions,
                icon: const Icon(Icons.security_rounded, size: 18),
                label: const Text('Review / grant Android permissions'),
              ),
              const SizedBox(height: 8),
              TextButton.icon(
                onPressed: (_working || service.isBusy) ? null : _disable,
                icon: const Icon(Icons.link_off_rounded, size: 18),
                label: const Text('Disable remote calling on this phone'),
                style: TextButton.styleFrom(
                  foregroundColor: AppColors.danger,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildIntro() {
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        gradient: const LinearGradient(
          colors: [Color(0xFF0F172A), Color(0xFF1E3A8A)],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        borderRadius: BorderRadius.circular(16),
      ),
      child: const Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(Icons.phone_in_talk_rounded, color: Colors.white, size: 22),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Web CRM calls through your Office SIM',
                  style: TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w800,
                    color: Colors.white,
                  ),
                ),
              ),
            ],
          ),
          SizedBox(height: 8),
          Text(
            'When you start “Call via Mobile SIM” in the web CRM, the request '
            'is delivered securely to this phone. The call always uses the '
            'verified Office SIM you selected — never a personal SIM. If '
            'Android blocks automatic dialling, WACRM shows a Tap to Call '
            'notification instead; the call starts only after you tap it.',
            style: TextStyle(
              fontSize: 12,
              height: 1.5,
              color: Color(0xFFCBD5E1),
            ),
          ),
          SizedBox(height: 10),
          Text(
            'Call connected is only reported when Android call-log evidence '
            'confirms the call actually connected. End Call is shown only on '
            'devices where Android allows WACRM to end the call.',
            style: TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: Color(0xFF94A3B8),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildMessage(String text, Color color) {
    return Container(
      margin: const EdgeInsets.only(bottom: 4),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.08),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Text(
        text,
        style: TextStyle(fontSize: 12, color: color, height: 1.4),
      ),
    );
  }

  Widget _buildStatusCard(MobileRemoteCallService service, String userName) {
    final configured = service.consentGranted && service.isRegistered;
    final color = configured ? AppColors.success : AppColors.warning;
    final device = service.lastDevice;
    final serverOnline = device?['online'] == true;
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                configured
                    ? Icons.verified_user_rounded
                    : Icons.mobile_off_rounded,
                color: color,
                size: 20,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  configured
                      ? 'Remote calling enabled'
                      : service.consentGranted
                      ? 'Not registered yet'
                      : 'Remote calling disabled',
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.w800,
                    color: color,
                  ),
                ),
              ),
              if (service.isBusy)
                const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
            ],
          ),
          const SizedBox(height: 10),
          _detailRow('Employee', userName),
          _detailRow(
            'Consent',
            service.consent == RemoteCallConsent.granted
                ? 'Granted'
                : service.consent == RemoteCallConsent.declined
                ? 'Declined'
                : 'Not given',
          ),
          _detailRow('Registration', service.isRegistered ? 'Active' : 'Inactive'),
          if (device != null)
            _detailRow(
              'Server status',
              serverOnline
                  ? 'Online / reachable'
                  : device['offline'] == true || device['online'] == false
                  ? 'Offline (heartbeat pending)'
                  : 'Registered',
            ),
          if ((service.deviceId ?? '').isNotEmpty)
            _detailRow('Device ID', service.deviceId!),
          _detailRow(
            'Device',
            [
              service.manufacturer,
              service.model,
            ].where((part) => part.trim().isNotEmpty).join(' ').trim().isEmpty
                ? service.deviceName
                : '${service.manufacturer} ${service.model}'.trim(),
          ),
          if (service.osVersion.isNotEmpty)
            _detailRow('Android', service.osVersion),
          if (service.appVersion.isNotEmpty)
            _detailRow('App version', service.appVersion),
          _detailRow(
            'Delivery',
            !configured
                ? 'Not active'
                : service.pollingDeliveryMode
                ? 'Background polling fallback'
                : service.fcmAvailable && service.tokenPresent
                ? 'Firebase push (FCM)'
                : 'Unavailable',
          ),
          if (service.backgroundPollingSupported)
            _detailRow(
              'Polling service',
              !service.pollingDeliveryMode
                  ? 'Off (FCM preferred)'
                  : service.backgroundPollingActive
                  ? 'Active (foreground notification)'
                  : 'Not running — reopen the app',
            ),
          _detailRow(
            'Push (FCM)',
            !service.fcmAvailable
                ? 'Firebase not configured on this build'
                : service.tokenPresent
                ? 'Token available'
                : 'Token missing',
          ),
          _detailRow(
            'End Call from web',
            service.pollingDeliveryMode
                ? 'Unavailable in polling mode — end on phone'
                : service.canEndCall
                ? 'Supported on this device'
                : 'Not supported — end on phone',
          ),
        ],
      ),
    );
  }

  Widget _buildPollingCard(MobileRemoteCallService service) {
    final active = service.backgroundPollingActive;
    final color = active ? AppColors.info : AppColors.warning;
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.07),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                active ? Icons.sync_rounded : Icons.sync_problem_rounded,
                size: 18,
                color: color,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  active
                      ? 'Background polling fallback is active'
                      : 'Background polling service is not running',
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textMain,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            active
                ? 'Push notifications are unavailable on this build, so WACRM '
                      'keeps a low-priority “Remote calling is on” notification '
                      'and checks the CRM for call requests about every 5 seconds '
                      'while remote calling is enabled. This uses more battery '
                      'than push notifications. Keep battery usage Unrestricted '
                      'so Android does not stop the service. Foreground requests '
                      'can auto-dial; background or locked requests show Tap to '
                      'Call. End Call from the web is not available in polling '
                      'mode yet.'
                : 'Push notifications are unavailable on this build, so WACRM '
                      'uses a foreground polling service instead. Reopen WACRM '
                      'from the launcher and set battery usage to Unrestricted. '
                      'Until the polling service is running, background or '
                      'locked call requests may not arrive.',
            style: const TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.textMuted,
            ),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            onPressed: () => service.openBatteryOptimizationSettings(),
            icon: const Icon(Icons.battery_saver_rounded, size: 18),
            label: const Text('Battery settings'),
          ),
        ],
      ),
    );
  }

  Widget _buildFirebaseWarning(MobileRemoteCallService service) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.danger.withValues(alpha: 0.07),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.danger.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            children: [
              Icon(Icons.cloud_off_rounded, size: 18, color: AppColors.danger),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Push notifications are not ready',
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textMain,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            service.fcmAvailable
                ? 'The FCM registration token is missing. Check that notifications '
                      'are allowed, Google Play services is available, and this '
                      'device has an internet connection, then tap Refresh '
                      'device registration.'
                : 'This build does not include Firebase configuration '
                      '(google-services.json) or Google Play services is '
                      'unavailable. Web call requests cannot be delivered until '
                      'Firebase is configured and the app is rebuilt.',
            style: const TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.textMuted,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildPermissionCard(MobileRemoteCallService service) {
    final p = service.permissions;
    final items = <(String, bool)>[
      ('Phone calling (place call)', p?.callPhone == true),
      ('Phone state / SIM info', p?.readPhoneState == true),
      ('Call log (confirm duration)', p?.readCallLog == true),
      ('Notifications (Tap to Call)', p?.postNotifications == true),
      ('Phone numbers', p?.readPhoneNumbers == true),
      ('Audio / recordings', p?.readMediaAudio == true),
      ('End call from web (optional)', p?.answerPhoneCalls == true),
    ];
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.warning.withValues(alpha: 0.4)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            children: [
              Icon(Icons.security_rounded, size: 18, color: AppColors.warning),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Required Android permissions',
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textMain,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          ...items.map(
            (item) => Padding(
              padding: const EdgeInsets.symmetric(vertical: 2),
              child: Row(
                children: [
                  Icon(
                    item.$2
                        ? Icons.check_circle_rounded
                        : Icons.cancel_rounded,
                    size: 15,
                    color: item.$2 ? AppColors.success : AppColors.danger,
                  ),
                  const SizedBox(width: 7),
                  Expanded(
                    child: Text(
                      item.$1,
                      style: const TextStyle(
                        fontSize: 11.5,
                        color: AppColors.textMuted,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 8),
          Row(
            children: [
              Expanded(
                child: WacrmButton(
                  text: 'Grant permissions',
                  icon: Icons.verified_user_outlined,
                  onPressed: _working ? null : _requestPermissions,
                ),
              ),
              const SizedBox(width: 8),
              TextButton(
                onPressed: () => service.openNotificationSettings(),
                child: const Text('Notification settings'),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildOfficeSimCard(MobileRemoteCallService service) {
    final mapping = service.officeSimMapping;
    final verified = mapping?.isVerified == true;
    final color = verified ? AppColors.success : AppColors.warning;
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                verified ? Icons.sim_card_rounded : Icons.warning_amber_rounded,
                size: 18,
                color: color,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  mapping == null
                      ? 'No Office SIM registered'
                      : verified
                      ? 'Office SIM verified: ${mapping.label}'
                      : 'Office SIM needs verification',
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: color,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          if (mapping != null) ...[
            if (mapping.simSlot != null)
              _detailRow('Slot', 'SIM ${mapping.simSlot! + 1}'),
            if ((mapping.phoneNumber ?? '').isNotEmpty)
              _detailRow('Number', mapping.phoneNumber!),
            if (mapping.carrierName.isNotEmpty)
              _detailRow('Carrier', mapping.carrierName),
          ],
          const SizedBox(height: 6),
          const Text(
            'Remote calls always use this verified Office SIM. If it is removed, '
            'replaced or unavailable, calls are blocked instead of falling back '
            'to a personal SIM.',
            style: TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.textMuted,
            ),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            onPressed: _openOfficeSim,
            icon: const Icon(Icons.sim_card_outlined, size: 18),
            label: Text(mapping == null ? 'Set up Office SIM' : 'Manage Office SIM'),
          ),
        ],
      ),
    );
  }

  Widget _buildBatteryCard(MobileRemoteCallService service) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.warning.withValues(alpha: 0.07),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.warning.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            children: [
              Icon(Icons.battery_alert_rounded, size: 18, color: AppColors.warning),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Background delivery may be delayed',
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textMain,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          const Text(
            'Allow WACRM to run in the background so call requests arrive with '
            'the app closed or the screen locked. On Samsung set battery usage '
            'to Unrestricted; on Xiaomi/Redmi allow Autostart; on Vivo/Oppo/'
            'Realme/OnePlus allow background activity and disable battery '
            'restrictions.',
            style: TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.textMuted,
            ),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            onPressed: () => service.openBatteryOptimizationSettings(),
            icon: const Icon(Icons.settings_rounded, size: 18),
            label: const Text('Open battery settings'),
          ),
        ],
      ),
    );
  }

  Widget _buildBackgroundCard(MobileRemoteCallService service) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Android automatic-call limits',
            style: TextStyle(
              fontSize: 13,
              fontWeight: FontWeight.w800,
              color: AppColors.textMain,
            ),
          ),
          const SizedBox(height: 6),
          const Text(
            'When WACRM is open in the foreground, a web call request can start '
            'through the Office SIM automatically after validation. When the '
            'app is in the background or the phone is locked, Android may block '
            'opening the dialer; WACRM then posts a high-priority Tap to Call '
            'notification. Tapping it opens WACRM and starts the call on the '
            'Office SIM. Requests expire after a short timeout and are never '
            'dialled after expiry.',
            style: TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.textMuted,
            ),
          ),
          if (service.backgroundPollingSupported) ...[
            const SizedBox(height: 6),
            const Text(
              'If push notifications are unavailable on this build, a '
              'low-priority foreground polling service keeps this phone '
              'reachable while remote calling is enabled. The same foreground '
              'auto-dial and background/locked Tap to Call rules apply.',
              style: TextStyle(
                fontSize: 11.5,
                height: 1.45,
                color: AppColors.textMuted,
              ),
            ),
          ],
          if (!service.notificationsEnabled) ...[
            const SizedBox(height: 8),
            const Text(
              'Notifications are disabled, so Tap to Call alerts cannot be shown.',
              style: TextStyle(
                fontSize: 11.5,
                fontWeight: FontWeight.w700,
                color: AppColors.danger,
              ),
            ),
            const SizedBox(height: 6),
            OutlinedButton.icon(
              onPressed: () => service.openNotificationSettings(),
              icon: const Icon(Icons.notifications_active_outlined, size: 18),
              label: const Text('Open notification settings'),
            ),
          ],
        ],
      ),
    );
  }

  Widget _detailRow(String label, String value) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 108,
            child: Text(
              label,
              style: const TextStyle(
                fontSize: 11.5,
                color: AppColors.textMuted,
              ),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: const TextStyle(
                fontSize: 11.5,
                fontWeight: FontWeight.w600,
                color: AppColors.textMain,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
