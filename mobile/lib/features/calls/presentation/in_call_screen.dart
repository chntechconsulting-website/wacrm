import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../../core/services/mobile_sim_call_service.dart';
import 'call_ui_theme.dart';

/// Dark in-call screen shown inside WACRM while a Mobile SIM call is active.
///
/// Only real controls are shown: device microphone mute, speakerphone route,
/// and Android Telecom end-call when the OS grants call-control permission.
/// Unsupported mockup buttons (keypad, recording, add call, etc.) are omitted.
class InCallScreen extends StatefulWidget {
  final MobileActiveCall call;
  final VoidCallback onMinimize;

  const InCallScreen({super.key, required this.call, required this.onMinimize});

  @override
  State<InCallScreen> createState() => _InCallScreenState();
}

class _InCallScreenState extends State<InCallScreen> {
  Timer? _clock;
  Timer? _endRetryTimer;
  bool _muting = false;
  bool _togglingSpeaker = false;
  bool _ending = false;
  bool _requestingPermission = false;
  String? _notice;

  @override
  void initState() {
    super.initState();
    _clock = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void didUpdateWidget(covariant InCallScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.call.callId != widget.call.callId) {
      _endRetryTimer?.cancel();
      _muting = false;
      _togglingSpeaker = false;
      _ending = false;
      _requestingPermission = false;
      _notice = null;
    }
  }

  @override
  void dispose() {
    _clock?.cancel();
    _endRetryTimer?.cancel();
    super.dispose();
  }

  Duration get _elapsed {
    final now = DateTime.now().toUtc();
    final base = widget.call.isConnected
        ? (widget.call.offhookAt ?? widget.call.startAt)
        : widget.call.startAt;
    final diff = now.difference(base);
    return diff.isNegative ? Duration.zero : diff;
  }

  String get _statusLabel {
    if (widget.call.isConnected) return 'In call';
    if (widget.call.isRinging) return 'Ringing…';
    return 'Calling…';
  }

  Future<void> _toggleMute() async {
    if (_muting) return;
    final target = !widget.call.muted;
    setState(() {
      _muting = true;
      _notice = null;
    });
    final applied = await MobileSimCallService.setMuted(target);
    if (!mounted) return;
    setState(() {
      _muting = false;
      if (!applied) {
        _notice = 'Could not change microphone mute on this device.';
      }
    });
  }

  Future<void> _toggleSpeaker() async {
    if (_togglingSpeaker) return;
    final target = !widget.call.speakerOn;
    setState(() {
      _togglingSpeaker = true;
      _notice = null;
    });
    final applied = await MobileSimCallService.setSpeakerphone(target);
    if (!mounted) return;
    setState(() {
      _togglingSpeaker = false;
      if (!applied) {
        _notice = 'Could not change the speaker route on this device.';
      }
    });
  }

  Future<void> _endCall() async {
    if (_ending) return;
    setState(() {
      _ending = true;
      _notice = null;
    });
    final accepted = await MobileSimCallService.endCall(
      callId: widget.call.callId,
    );
    if (!mounted) return;
    if (!accepted) {
      setState(() {
        _ending = false;
        _notice =
            'Android did not accept the end-call request. '
            'End the call from your Phone app.';
      });
      return;
    }
    // Keep the end button busy while the device tears the call down. If the
    // call is still reported active after a few seconds, let the user retry.
    _endRetryTimer?.cancel();
    _endRetryTimer = Timer(const Duration(seconds: 4), () {
      if (!mounted || !_ending) return;
      final live = MobileSimCallService.activeCallNotifier.value;
      if (live == null || live.callId != widget.call.callId) return;
      setState(() {
        _ending = false;
        _notice = 'The call is still active. End it from your Phone app.';
      });
    });
  }

  Future<void> _requestEndCallPermission() async {
    if (_requestingPermission) return;
    setState(() {
      _requestingPermission = true;
      _notice = null;
    });
    final granted = await MobileSimCallService.requestEndCallPermission();
    if (!mounted) return;
    setState(() {
      _requestingPermission = false;
      if (!granted) {
        _notice =
            'Call controls permission was not granted. '
            'End the call from your Phone app.';
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final call = widget.call;
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: const SystemUiOverlayStyle(
        statusBarColor: Colors.transparent,
        statusBarIconBrightness: Brightness.light,
        statusBarBrightness: Brightness.dark,
        systemNavigationBarColor: CallUiColors.backgroundBottom,
        systemNavigationBarIconBrightness: Brightness.light,
      ),
      child: Material(
        color: CallUiColors.backgroundTop,
        child: DecoratedBox(
          decoration: const BoxDecoration(gradient: CallUiColors.pageGradient),
          child: SafeArea(
            child: Column(
              children: [
                _buildTopBar(call),
                Expanded(
                  child: Center(
                    child: SingleChildScrollView(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 24,
                        vertical: 12,
                      ),
                      child: _buildIdentity(call),
                    ),
                  ),
                ),
                _buildControls(call),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildTopBar(MobileActiveCall call) {
    final simLabel = call.displaySimLabel;
    return Padding(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 4),
      child: Row(
        children: [
          _RoundIconButton(
            icon: Icons.keyboard_arrow_down_rounded,
            tooltip: 'Minimize call screen',
            onPressed: widget.onMinimize,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Center(
              child: Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: 12,
                  vertical: 7,
                ),
                decoration: BoxDecoration(
                  color: const Color(0xFF10261F),
                  borderRadius: BorderRadius.circular(999),
                  border: Border.all(color: const Color(0xFF1F4D42)),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const Icon(
                      Icons.sim_card_rounded,
                      size: 15,
                      color: CallUiColors.speaking,
                    ),
                    const SizedBox(width: 6),
                    Flexible(
                      child: Text(
                        simLabel == null
                            ? 'Mobile SIM call'
                            : '$simLabel • Mobile SIM',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF9FE8D8),
                          letterSpacing: 0.2,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
          const SizedBox(width: 8),
          const SizedBox(width: 44),
        ],
      ),
    );
  }

  Widget _buildIdentity(MobileActiveCall call) {
    final hasContactName = call.contactName?.trim().isNotEmpty == true;
    final phoneSubtitle = call.displaySubtitle;
    final connected = call.isConnected;
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 108,
          height: 108,
          alignment: Alignment.center,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            gradient: const LinearGradient(
              begin: Alignment.topLeft,
              end: Alignment.bottomRight,
              colors: [Color(0xFF20304C), Color(0xFF0E1729)],
            ),
            border: Border.all(color: const Color(0x5534D399), width: 1.5),
            boxShadow: const [
              BoxShadow(
                color: Color(0x2E2DD4BF),
                blurRadius: 32,
                spreadRadius: 2,
              ),
            ],
          ),
          child: hasContactName
              ? Text(
                  callInitials(call.contactName, call.phone),
                  style: const TextStyle(
                    fontSize: 34,
                    fontWeight: FontWeight.w800,
                    color: CallUiColors.textPrimary,
                    letterSpacing: 1,
                  ),
                )
              : const Icon(
                  Icons.person_rounded,
                  size: 54,
                  color: Color(0xFF93C5FD),
                ),
        ),
        const SizedBox(height: 26),
        Text(
          call.displayTitle,
          textAlign: TextAlign.center,
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: const TextStyle(
            fontSize: 28,
            height: 1.15,
            fontWeight: FontWeight.w800,
            color: CallUiColors.textPrimary,
            letterSpacing: -0.3,
          ),
        ),
        if (phoneSubtitle.isNotEmpty) ...[
          const SizedBox(height: 8),
          Text(
            phoneSubtitle,
            textAlign: TextAlign.center,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w500,
              color: CallUiColors.textSecondary,
              letterSpacing: 0.5,
            ),
          ),
        ],
        const SizedBox(height: 20),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 9),
          decoration: BoxDecoration(
            color: const Color(0xFF0F1A2E),
            borderRadius: BorderRadius.circular(999),
            border: Border.all(color: CallUiColors.surfaceBorder),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 8,
                height: 8,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: connected
                      ? CallUiColors.accentBright
                      : const Color(0xFFFBBF24),
                  boxShadow: [
                    BoxShadow(
                      color:
                          (connected
                                  ? CallUiColors.accentBright
                                  : const Color(0xFFFBBF24))
                              .withValues(alpha: 0.45),
                      blurRadius: 8,
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              Text(
                _statusLabel,
                style: const TextStyle(
                  fontSize: 13.5,
                  fontWeight: FontWeight.w700,
                  color: CallUiColors.textPrimary,
                ),
              ),
              Container(
                width: 1,
                height: 14,
                margin: const EdgeInsets.symmetric(horizontal: 10),
                color: CallUiColors.surfaceBorder,
              ),
              Text(
                formatCallDuration(_elapsed),
                style: const TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                  color: CallUiColors.textPrimary,
                  letterSpacing: 0.6,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildControls(MobileActiveCall call) {
    final showEndCall = call.canEndCall;
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 8, 20, 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceEvenly,
            children: [
              if (call.canMute)
                _CallControlButton(
                  icon: call.muted ? Icons.mic_off_rounded : Icons.mic_rounded,
                  label: call.muted ? 'Muted' : 'Mute',
                  active: call.muted,
                  busy: _muting,
                  onPressed: _ending ? null : _toggleMute,
                ),
              if (call.canSpeaker)
                _CallControlButton(
                  icon: Icons.volume_up_rounded,
                  label: 'Speaker',
                  active: call.speakerOn,
                  busy: _togglingSpeaker,
                  onPressed: _ending ? null : _toggleSpeaker,
                ),
              if (showEndCall)
                _CallControlButton(
                  icon: Icons.call_end_rounded,
                  label: 'End call',
                  danger: true,
                  busy: _ending,
                  onPressed: _endCall,
                ),
            ],
          ),
          if (!showEndCall) ...[
            const SizedBox(height: 18),
            _buildEndCallUnavailable(call),
          ],
          if (_notice != null) ...[
            const SizedBox(height: 14),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              decoration: BoxDecoration(
                color: const Color(0xFF2A1518),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: const Color(0xFF5B262B)),
              ),
              child: Row(
                children: [
                  const Icon(
                    Icons.info_outline_rounded,
                    size: 17,
                    color: CallUiColors.dangerBright,
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      _notice!,
                      style: const TextStyle(
                        fontSize: 12,
                        height: 1.35,
                        fontWeight: FontWeight.w600,
                        color: Color(0xFFFECACA),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildEndCallUnavailable(MobileActiveCall call) {
    if (call.canRequestEndCall) {
      return Container(
        width: double.infinity,
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        decoration: BoxDecoration(
          color: CallUiColors.surface,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: CallUiColors.surfaceBorder),
        ),
        child: Row(
          children: [
            const Icon(
              Icons.phone_disabled_rounded,
              size: 20,
              color: CallUiColors.textSecondary,
            ),
            const SizedBox(width: 10),
            const Expanded(
              child: Text(
                'Allow call controls to end this call from WACRM.',
                style: TextStyle(
                  fontSize: 12.5,
                  height: 1.35,
                  fontWeight: FontWeight.w600,
                  color: CallUiColors.textSecondary,
                ),
              ),
            ),
            const SizedBox(width: 8),
            TextButton(
              onPressed: _requestingPermission
                  ? null
                  : _requestEndCallPermission,
              style: TextButton.styleFrom(
                foregroundColor: CallUiColors.speaking,
                textStyle: const TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w800,
                ),
              ),
              child: _requestingPermission
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: CallUiColors.speaking,
                      ),
                    )
                  : const Text('Allow'),
            ),
          ],
        ),
      );
    }
    return const Text(
      'End this call from your Phone app. In-app end-call is not supported on this Android version.',
      textAlign: TextAlign.center,
      style: TextStyle(
        fontSize: 12,
        height: 1.35,
        color: CallUiColors.textMuted,
      ),
    );
  }
}

class _RoundIconButton extends StatelessWidget {
  final IconData icon;
  final String tooltip;
  final VoidCallback onPressed;

  const _RoundIconButton({
    required this.icon,
    required this.tooltip,
    required this.onPressed,
  });

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: Material(
        color: CallUiColors.surface,
        shape: const CircleBorder(
          side: BorderSide(color: CallUiColors.surfaceBorder),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: onPressed,
          customBorder: const CircleBorder(),
          child: SizedBox(
            width: 44,
            height: 44,
            child: Icon(icon, size: 26, color: CallUiColors.textPrimary),
          ),
        ),
      ),
    );
  }
}

class _CallControlButton extends StatelessWidget {
  final IconData icon;
  final String label;
  final bool active;
  final bool danger;
  final bool busy;
  final VoidCallback? onPressed;

  const _CallControlButton({
    required this.icon,
    required this.label,
    this.active = false,
    this.danger = false,
    this.busy = false,
    this.onPressed,
  });

  @override
  Widget build(BuildContext context) {
    final enabled = onPressed != null && !busy;
    final background = danger
        ? CallUiColors.danger
        : active
        ? CallUiColors.speaking
        : CallUiColors.surfaceElevated;
    final foreground = danger
        ? Colors.white
        : active
        ? const Color(0xFF04201C)
        : CallUiColors.textPrimary;
    final borderColor = danger
        ? const Color(0x33FFFFFF)
        : active
        ? const Color(0x5534D399)
        : CallUiColors.surfaceBorder;
    final labelColor = danger
        ? const Color(0xFFFCA5A5)
        : active
        ? CallUiColors.textPrimary
        : CallUiColors.textSecondary;

    return Semantics(
      button: true,
      enabled: enabled,
      label: label,
      child: InkWell(
        onTap: enabled ? onPressed : null,
        borderRadius: BorderRadius.circular(22),
        child: Padding(
          padding: const EdgeInsets.all(4),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 72,
                height: 72,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: background,
                  border: Border.all(color: borderColor),
                ),
                child: busy
                    ? SizedBox(
                        width: 24,
                        height: 24,
                        child: CircularProgressIndicator(
                          strokeWidth: 2.4,
                          valueColor: AlwaysStoppedAnimation<Color>(foreground),
                        ),
                      )
                    : Icon(icon, size: 30, color: foreground),
              ),
              const SizedBox(height: 9),
              Text(
                label,
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w600,
                  color: labelColor,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Compact pill shown when the in-call screen is minimized.
class MinimizedCallPill extends StatefulWidget {
  final MobileActiveCall call;
  final VoidCallback onRestore;

  const MinimizedCallPill({
    super.key,
    required this.call,
    required this.onRestore,
  });

  @override
  State<MinimizedCallPill> createState() => _MinimizedCallPillState();
}

class _MinimizedCallPillState extends State<MinimizedCallPill> {
  Timer? _clock;

  @override
  void initState() {
    super.initState();
    _clock = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _clock?.cancel();
    super.dispose();
  }

  Duration get _elapsed {
    final now = DateTime.now().toUtc();
    final base = widget.call.isConnected
        ? (widget.call.offhookAt ?? widget.call.startAt)
        : widget.call.startAt;
    final diff = now.difference(base);
    return diff.isNegative ? Duration.zero : diff;
  }

  @override
  Widget build(BuildContext context) {
    final call = widget.call;
    final status = call.isConnected
        ? 'In call'
        : call.isRinging
        ? 'Ringing'
        : 'Calling';
    return Tooltip(
      message: 'Return to call screen',
      child: Material(
        color: CallUiColors.pillSurface,
        elevation: 12,
        shadowColor: Colors.black87,
        shape: const StadiumBorder(
          side: BorderSide(color: CallUiColors.surfaceBorder),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: widget.onRestore,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Container(
                  width: 10,
                  height: 10,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: call.isConnected
                        ? CallUiColors.accentBright
                        : const Color(0xFFFBBF24),
                  ),
                ),
                const SizedBox(width: 10),
                Flexible(
                  child: Text(
                    '$status ${formatCallDuration(_elapsed)} · ${call.displayTitle}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontSize: 13.5,
                      fontWeight: FontWeight.w700,
                      color: CallUiColors.textPrimary,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                const Icon(
                  Icons.keyboard_arrow_up_rounded,
                  size: 20,
                  color: CallUiColors.textSecondary,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// Global overlay that shows [InCallScreen] while a native SIM call is active.
class MobileSimCallOverlay extends StatefulWidget {
  final Widget child;

  const MobileSimCallOverlay({super.key, required this.child});

  @override
  State<MobileSimCallOverlay> createState() => MobileSimCallOverlayState();
}

class MobileSimCallOverlayState extends State<MobileSimCallOverlay>
    with WidgetsBindingObserver {
  bool _minimized = false;
  String? _callId;
  late final OverlayEntry _entry;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    MobileSimCallService.activeCallNotifier.addListener(_onCallChanged);
    _callId = MobileSimCallService.activeCallNotifier.value?.callId;
    _entry = OverlayEntry(builder: _buildOverlay);
  }

  @override
  void didUpdateWidget(covariant MobileSimCallOverlay oldWidget) {
    super.didUpdateWidget(oldWidget);
    _entry.markNeedsBuild();
  }

  @override
  void dispose() {
    MobileSimCallService.activeCallNotifier.removeListener(_onCallChanged);
    WidgetsBinding.instance.removeObserver(this);
    _entry.remove();
    _entry.dispose();
    super.dispose();
  }

  void _refreshOverlay() {
    if (!mounted) return;
    _entry.markNeedsBuild();
  }

  void _onCallChanged() {
    if (!mounted) return;
    final call = MobileSimCallService.activeCallNotifier.value;
    if (call == null) {
      _callId = null;
      _minimized = false;
    } else if (_callId != call.callId) {
      _callId = call.callId;
      _minimized = false;
    }
    _refreshOverlay();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(MobileSimCallService.refreshActiveCall());
    }
  }

  /// Consumes a system back press while the in-call screen is expanded by
  /// minimizing it to the compact pill. Returns false when nothing was
  /// consumed so normal navigation can proceed.
  bool handleBackPressed() {
    if (MobileSimCallService.activeCallNotifier.value == null) return false;
    if (_minimized) return false;
    _minimized = true;
    _refreshOverlay();
    return true;
  }

  @override
  Future<bool> didPopRoute() async => handleBackPressed();

  Widget _buildOverlay(BuildContext context) {
    final call = MobileSimCallService.activeCallNotifier.value;
    return Stack(
      fit: StackFit.expand,
      children: [
        widget.child,
        if (call != null && !_minimized)
          Positioned.fill(
            child: InCallScreen(
              key: ValueKey('in-call-${call.callId}'),
              call: call,
              onMinimize: () {
                _minimized = true;
                _refreshOverlay();
              },
            ),
          ),
        if (call != null && _minimized)
          Positioned(
            left: 16,
            right: 16,
            bottom: 16,
            child: SafeArea(
              top: false,
              child: Center(
                child: MinimizedCallPill(
                  key: ValueKey('minimized-call-${call.callId}'),
                  call: call,
                  onRestore: () {
                    _minimized = false;
                    _refreshOverlay();
                  },
                ),
              ),
            ),
          ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    // The overlay sits above the app's Navigator (MaterialApp.builder), so it
    // provides its own Overlay for Tooltip and other overlay-based widgets.
    return Overlay(initialEntries: <OverlayEntry>[_entry]);
  }
}
