import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/notifications/models/lead_assignment_popup_model.dart';
import 'package:mobile/features/notifications/presentation/lead_assignment_popup_dialog.dart';

void main() {
  testWidgets(
    'renders the assignment snapshot and View Lead returns the view action',
    (tester) async {
      await tester.binding.setSurfaceSize(const Size(360, 640));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final popup = LeadAssignmentPopupModel(
        notificationId: 42,
        leadId: 101,
        title: 'New Lead Assigned!',
        message: 'Priya Sharma was assigned to you.',
        leadName: 'Priya Sharma',
        companyName: 'Sharma Traders',
        phoneNumber: '+91 98765 43210',
        leadSource: 'Meta',
        assignedBy: 'Chandra Mohan',
        assignedAt: '2026-12-10T06:45:00Z',
        isBulk: true,
      );

      String? action;
      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: Center(
                child: ElevatedButton(
                  onPressed: () async {
                    action = await showDialog<String>(
                      context: context,
                      barrierDismissible: false,
                      builder: (_) =>
                          LeadAssignmentPopupDialog(popup: popup),
                    );
                  },
                  child: const Text('Open popup'),
                ),
              ),
            ),
          ),
        ),
      );

      await tester.tap(find.text('Open popup'));
      await tester.pumpAndSettle();

      expect(find.text('New Lead Assigned!'), findsOneWidget);
      expect(find.text('Priya Sharma'), findsOneWidget);
      expect(find.text('Sharma Traders'), findsOneWidget);
      expect(find.text('+91 98765 43210'), findsOneWidget);
      expect(find.text('Meta'), findsOneWidget);
      expect(find.text('Chandra Mohan'), findsOneWidget);
      expect(find.text('This lead was part of a bulk assignment.'), findsOneWidget);
      expect(tester.takeException(), isNull);

      await tester.tap(find.text('View Lead'));
      await tester.pumpAndSettle();

      expect(action, 'view');
      expect(find.text('New Lead Assigned!'), findsNothing);
    },
  );
}
