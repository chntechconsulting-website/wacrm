import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/support/models/support_models.dart';

void main() {
  group('Support Manager overview contact targets', () {
    test('parses phone and primary_poc for pending issues and follow-ups', () {
      final overview = SupportManagerOverview.fromJson(<String, dynamic>{
        'pending_issues': [
          {
            'interaction_id': 11,
            'lead_id': 22,
            'customer_id': 33,
            'customer_name': 'Acme Site',
            'pending_issues': 'Confirm login tomorrow.',
            'handling_employee_id': 55,
            'handling_employee_name': 'Support Agent',
            'interaction_at': '2026-12-19T10:00:00',
            'phone': '9899000111',
            'primary_poc': {
              'id': 44,
              'lead_id': 22,
              'customer_id': 33,
              'name': 'Site Contact',
              'mobile': '9000000001',
              'is_primary': true,
            },
          },
        ],
        'overdue_follow_ups': [
          {
            'interaction_id': 12,
            'lead_id': 23,
            'customer_name': 'Overdue Customer',
            'follow_up_at': '2026-12-18T10:00:00',
            'next_action': 'Call back',
            'phone': '9899000222',
            'primary_poc': null,
          },
        ],
        'upcoming_follow_ups': [
          {
            'interaction_id': 13,
            'lead_id': 24,
            'customer_name': 'Upcoming Customer',
            'follow_up_at': '2026-12-20T10:00:00',
            'next_action': 'Share update',
            'phone': '9899000333',
            'primary_poc': {
              'id': 45,
              'lead_id': 24,
              'name': 'NOC Contact',
              'mobile': '9000000002',
              'is_primary': true,
            },
          },
        ],
      });

      final issue = overview.pendingIssues.single;
      expect(issue.phone, '9899000111');
      expect(issue.primaryPoc?.id, 44);
      expect(issue.primaryPoc?.name, 'Site Contact');
      expect(issue.primaryPoc?.mobile, '9000000001');
      expect(issue.primaryPoc?.isPrimary, isTrue);

      final overdue = overview.overdueFollowUps.single;
      expect(overdue.phone, '9899000222');
      expect(overdue.primaryPoc, isNull);

      final upcoming = overview.upcomingFollowUps.single;
      expect(upcoming.phone, '9899000333');
      expect(upcoming.primaryPoc?.id, 45);
      expect(upcoming.primaryPoc?.mobile, '9000000002');
    });

    test('keeps contact targets optional for older payloads', () {
      final issue = SupportPendingIssue.fromJson(<String, dynamic>{
        'interaction_id': 1,
      });
      final followup = SupportFollowupMonitorItem.fromJson(<String, dynamic>{
        'interaction_id': 2,
      });

      expect(issue.phone, isNull);
      expect(issue.primaryPoc, isNull);
      expect(followup.phone, isNull);
      expect(followup.primaryPoc, isNull);
    });
  });
}
