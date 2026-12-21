import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'core/constants/app_theme.dart';
import 'core/widgets/loading_indicator.dart';
import 'core/widgets/pingo_mascot_widget.dart';
import 'core/services/mobile_remote_call_service.dart';
import 'features/activities/providers/activities_provider.dart';
import 'features/auth/presentation/landing_welcome_screen.dart';
import 'features/auth/presentation/login_screen.dart';
import 'features/auth/providers/auth_provider.dart';
import 'features/calls/presentation/in_call_screen.dart';
import 'features/calls/providers/calls_provider.dart';
import 'features/customers/providers/customers_provider.dart';
import 'features/dashboard/providers/dashboard_provider.dart';
import 'features/deals/providers/deals_provider.dart';
import 'features/field_visits/providers/field_visits_provider.dart';
import 'features/followups/providers/followups_provider.dart';
import 'features/leads/providers/leads_provider.dart';
import 'features/navigation/main_navigation_shell.dart';
import 'features/notifications/providers/notifications_provider.dart';
import 'features/quotations/providers/quotations_provider.dart';
import 'features/support/providers/support_provider.dart';
import 'features/support/providers/support_customers_provider.dart';
import 'features/support/providers/support_manager_provider.dart';

class WaCrmApp extends StatefulWidget {
  const WaCrmApp({super.key});

  @override
  State<WaCrmApp> createState() => _WaCrmAppState();
}

class _WaCrmAppState extends State<WaCrmApp> with WidgetsBindingObserver {
  final GlobalKey<MobileSimCallOverlayState> _callOverlayKey =
      GlobalKey<MobileSimCallOverlayState>();

  @override
  void initState() {
    super.initState();
    // Register before MaterialApp's own observer so the active call screen
    // consumes the first system back press (minimizing instead of popping the
    // page underneath it).
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Future<bool> didPopRoute() async {
    return _callOverlayKey.currentState?.handleBackPressed() ?? false;
  }

  @override
  Widget build(BuildContext context) {
    return MultiProvider(
      providers: [
        ChangeNotifierProvider(create: (_) => AuthProvider()..initAuth()),
        ChangeNotifierProvider.value(value: MobileRemoteCallService.instance),
        ChangeNotifierProvider(create: (_) => DashboardProvider()),
        ChangeNotifierProvider(create: (_) => LeadsProvider()),
        ChangeNotifierProvider(create: (_) => CustomersProvider()),
        ChangeNotifierProvider(create: (_) => FollowupsProvider()),
        ChangeNotifierProvider(create: (_) => FieldVisitsProvider()),
        ChangeNotifierProvider(create: (_) => ActivitiesProvider()),
        ChangeNotifierProvider(create: (_) => DealsProvider()),
        ChangeNotifierProvider(create: (_) => QuotationsProvider()),
        ChangeNotifierProvider(create: (_) => CallsProvider()),
        ChangeNotifierProvider(create: (_) => SupportProvider()),
        ChangeNotifierProvider(create: (_) => SupportCustomersProvider()),
        ChangeNotifierProvider(create: (_) => SupportManagerProvider()),
        ChangeNotifierProvider(create: (_) => NotificationsProvider()),
      ],
      child: MaterialApp(
        title: 'WACRM Mobile',
        debugShowCheckedModeBanner: false,
        theme: AppTheme.lightTheme,
        builder: (context, child) => MobileSimCallOverlay(
          key: _callOverlayKey,
          child: child ?? const SizedBox.shrink(),
        ),
        home: const AuthGate(),
      ),
    );
  }
}

class AuthGate extends StatefulWidget {
  const AuthGate({super.key});

  @override
  State<AuthGate> createState() => _AuthGateState();
}

class _AuthGateState extends State<AuthGate> {
  PageController? _pageController;
  bool _hasSeenLanding = false;
  AuthStatus _lastStatus = AuthStatus.uninitialized;

  @override
  void dispose() {
    _pageController?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final authProvider = context.watch<AuthProvider>();
    final currentStatus = authProvider.status;

    // Detect logout transition: user was authenticated and signed out
    if (_lastStatus == AuthStatus.authenticated &&
        currentStatus == AuthStatus.unauthenticated) {
      _hasSeenLanding = true;
      _pageController?.dispose();
      _pageController = PageController(initialPage: 1);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) {
          Navigator.of(
            context,
            rootNavigator: true,
          ).popUntil((route) => route.isFirst);
        }
      });
    }
    _lastStatus = currentStatus;

    switch (currentStatus) {
      case AuthStatus.uninitialized:
      case AuthStatus.loading:
        if (authProvider.currentUser != null) {
          return const MainNavigationShell();
        }
        return const Scaffold(
          body: LoadingIndicator(
            message: 'Starting WACRM Mobile...',
            showMascot: true,
            mascotPose: PingoPoses.walk,
          ),
        );
      case AuthStatus.authenticated:
        _hasSeenLanding = true;
        return const MainNavigationShell();
      case AuthStatus.unauthenticated:
        _pageController ??= PageController(
          initialPage: _hasSeenLanding ? 1 : 0,
        );
        return PageView(
          controller: _pageController!,
          children: [
            LandingWelcomeScreen(
              onContinue: () {
                _hasSeenLanding = true;
                _pageController?.animateToPage(
                  1,
                  duration: const Duration(milliseconds: 350),
                  curve: Curves.easeInOut,
                );
              },
            ),
            const LoginScreen(),
          ],
        );
    }
  }
}
