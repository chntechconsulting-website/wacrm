import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/auth/models/user_model.dart';
import 'package:mobile/features/auth/providers/auth_provider.dart';
import 'package:mobile/features/calls/presentation/dialer_screen.dart';
import 'package:mobile/features/dashboard/models/dashboard_stats_model.dart';
import 'package:mobile/features/dashboard/providers/dashboard_provider.dart';
import 'package:mobile/features/support/models/support_models.dart';
import 'package:mobile/features/support/presentation/support_manager_dashboard_screen.dart';
import 'package:mobile/features/support/providers/support_manager_provider.dart';
import 'package:provider/provider.dart';

class _FakeAuthProvider extends AuthProvider {
  _FakeAuthProvider(this._user);

  final UserModel _user;

  @override
  UserModel? get currentUser => _user;
}

class _FakeDashboardProvider extends DashboardProvider {
  @override
  DashboardStatsModel? get stats => null;

  @override
  bool get isLoading => false;

  @override
  String? get errorMessage => null;

  @override
  Future<void> fetchDashboardStats({bool showLoading = true}) async {}
}

class _FakeSupportManagerProvider extends SupportManagerProvider {
  _FakeSupportManagerProvider({
    required this.overviewData,
    this.trialData = const [],
    this.backupData = const [],
  });

  final SupportManagerOverview overviewData;
  final List<SupportCustomer> trialData;
  final List<SupportBackupCustomer> backupData;

  @override
  SupportManagerOverview? get overview => overviewData;

  @override
  List<SupportEmployee> get employees => overviewData.employees;

  @override
  List<SupportBackupCustomer> get backupCustomers => backupData;

  @override
  List<SupportCustomer> get trialCustomers => trialData;

  @override
  List<SupportTeamPerformanceRow> get teamPerformance => const [];

  @override
  int get assignedTotal => 2;

  @override
  bool get isLoading => false;

  @override
  String? get errorMessage => null;

  @override
  Future<void> fetchAll({bool showLoading = true}) async {}
}

UserModel _supportManagerUser({
  required Map<String, dynamic> callsPermission,
  Map<String, dynamic>? customersPermission,
  Map<String, dynamic>? leadsPermission,
}) {
  return UserModel(
    id: 7,
    username: 'kumar',
    role: 'SUPPORT_MANAGER',
    department: 'SUPPORT',
    name: 'Kumar',
    email: 'kumar@example.com',
    status: 'ACTIVE',
    isActive: true,
    permissions: {
      'calls': callsPermission,
      'customers': ?customersPermission,
      'leads': ?leadsPermission,
    },
  );
}

SupportManagerOverview _overview() {
  return SupportManagerOverview(
    employees: const [
      SupportEmployee(
        employeeId: 1,
        employeeName: 'Asha Support',
        online: true,
        available: true,
        assignedCustomerCount: 2,
      ),
    ],
    pendingIssues: const [
      SupportPendingIssue(
        interactionId: 1,
        leadId: 101,
        customerId: 11,
        customerName: 'Phone Issue Co',
        pendingIssues: 'POS not syncing',
        handlingEmployeeName: 'Asha Support',
        interactionAt: '2026-12-19T09:00:00',
        phone: '9899000111',
        primaryPoc: SupportPoc(
          id: 1,
          leadId: 101,
          customerId: 11,
          name: 'Primary Contact',
          mobile: '9000000001',
          isPrimary: true,
        ),
      ),
      SupportPendingIssue(
        interactionId: 2,
        leadId: 102,
        customerName: 'No Phone Issue',
        pendingIssues: 'Need help',
      ),
    ],
    overdueFollowUps: const [
      SupportFollowupMonitorItem(
        interactionId: 3,
        leadId: 103,
        customerName: 'Overdue Co',
        followUpAt: '2026-12-18T10:00:00',
        nextAction: 'Call back',
        phone: '9899000222',
      ),
    ],
    upcomingFollowUps: const [
      SupportFollowupMonitorItem(
        interactionId: 4,
        leadId: 104,
        customerName: 'Upcoming Co',
        followUpAt: '2026-12-20T10:00:00',
        nextAction: 'Share update',
        primaryPoc: SupportPoc(
          id: 2,
          leadId: 104,
          name: 'NOC Contact',
          mobile: '9000000002',
        ),
      ),
    ],
  );
}

List<SupportCustomer> _trialCustomers() {
  return const [
    SupportCustomer(
      id: 21,
      leadId: 201,
      customerId: 31,
      name: 'Trial Co',
      contactPerson: 'Trial Contact',
      supportStatus: 'TRIAL',
      onboardingStatus: 'ONBOARDING',
      priority: 'HIGH',
      trialEndDate: '2026-12-25',
      trialStatus: 'ACTIVE',
      phone: '9899000333',
    ),
  ];
}

List<SupportBackupCustomer> _backupCustomers() {
  return const [
    SupportBackupCustomer(
      history: SupportHistory(
        leadId: 202,
        customerName: 'Backup Co',
        phone: '9899000444',
        summary: SupportHistorySummary(),
      ),
    ),
  ];
}

Future<void> _pumpDashboard(
  WidgetTester tester, {
  required UserModel user,
  VoidCallback? onNavigateToCalls,
}) async {
  await tester.pumpWidget(
    MultiProvider(
      providers: [
        ChangeNotifierProvider<AuthProvider>.value(
          value: _FakeAuthProvider(user),
        ),
        ChangeNotifierProvider<SupportManagerProvider>.value(
          value: _FakeSupportManagerProvider(
            overviewData: _overview(),
            trialData: _trialCustomers(),
            backupData: _backupCustomers(),
          ),
        ),
        ChangeNotifierProvider<DashboardProvider>.value(
          value: _FakeDashboardProvider(),
        ),
      ],
      child: MaterialApp(
        home: SupportManagerDashboardScreen(
          onNavigateToCalls: onNavigateToCalls,
        ),
      ),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'Support Manager sees Call Logs, Dial Pad and quick-call buttons with calls permission',
    (tester) async {
      var callsOpened = false;
      await _pumpDashboard(
        tester,
        user: _supportManagerUser(
          callsPermission: const {
            'has_access': true,
            'can_view': true,
            'can_call': true,
          },
        ),
        onNavigateToCalls: () => callsOpened = true,
      );

      expect(find.text('Call Logs'), findsOneWidget);
      expect(find.byTooltip('Call Logs'), findsOneWidget);
      expect(find.text("Today's Support calls"), findsOneWidget);
      expect(find.text('Dial Pad'), findsOneWidget);
      expect(find.text('Place a customer call'), findsOneWidget);

      // Pending issue (phone), overdue follow-up, upcoming follow-up (POC),
      // trial customer and backup customer all expose a call action. The
      // pending issue without a phone/POC does not.
      expect(find.byTooltip('Call customer'), findsNWidgets(5));

      await tester.tap(find.byTooltip('Call Logs'));
      await tester.pump();
      expect(callsOpened, isTrue);

      await tester.ensureVisible(find.text('Dial Pad'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Dial Pad'));
      await tester.pumpAndSettle();

      expect(find.byType(DialerScreen), findsOneWidget);
      expect(find.text('Enter a number'), findsOneWidget);
    },
  );

  testWidgets(
    'Call Logs, Dial Pad and call buttons stay hidden without call permissions',
    (tester) async {
      await _pumpDashboard(
        tester,
        user: _supportManagerUser(
          callsPermission: const {
            'has_access': false,
            'can_view': false,
            'can_call': false,
          },
          customersPermission: const {
            'has_access': false,
            'can_view': false,
            'can_call': false,
          },
          leadsPermission: const {
            'has_access': false,
            'can_view': false,
            'can_call': false,
          },
        ),
      );

      expect(find.text('Call Logs'), findsNothing);
      expect(find.byTooltip('Call Logs'), findsNothing);
      expect(find.text('Dial Pad'), findsNothing);
      expect(find.byTooltip('Call customer'), findsNothing);

      // The six original Support Manager snapshot cards remain.
      expect(find.text('Team Customers'), findsOneWidget);
      expect(find.text('Open Issues'), findsOneWidget);
      expect(find.text('Overdue Follow-ups'), findsOneWidget);
      expect(find.text('Upcoming Follow-ups'), findsOneWidget);
      expect(find.text('Backup Assignments'), findsOneWidget);
      expect(find.text('Trial / Expiry Watch'), findsOneWidget);
    },
  );
}
