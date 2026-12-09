"""Converted Leads must be dated by the conversion event, not lead creation.

Regression coverage for the Team Insights KPI that previously counted only
leads *created* inside the selected period. A deal created before the period
but won/onboarded inside it must be counted, while a deal converted before the
period must stay excluded.
"""

import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import (  # noqa: F401 - imported so create_all sees every table
    Base as _Base,
    Customer,
    Employee,
    Lead,
    LeadStatusHistory,
    SupportHandoff,
    User,
)
from services.team_insights_service import (
    IST_OFFSET,
    InsightsFilters,
    build_dashboard,
    get_metric_records,
)
from utils.timezone import get_ist_now


class ConvertedLeadWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "team_insights_converted.db")
        cls.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine)

        now = get_ist_now()

        db = cls.Session()
        user = User(
            id=1,
            username="admin",
            hashed_password="x",
            role="ADMIN",
            is_active=True,
        )
        employee = Employee(
            id=1,
            user_id=1,
            name="Sales Rep",
            email="sales.rep@company.com",
            username="salesrep",
            role="SALES_EXECUTIVE",
            department="SALES",
            status="ACTIVE",
        )
        db.add_all([user, employee])

        # Converted before the period and excluded.
        converted_before_window = Lead(
            name="Lead Converted Before Window",
            phone="+919000000001",
            status="WON",
            source="MANUAL",
            assigned_to=1,
            created_at=now - timedelta(days=45),
            updated_at=now - timedelta(days=40),
        )
        # Created before the period but converted inside it: the regression.
        old_lead_recent_conversion = Lead(
            name="Old Lead Converted In Window",
            phone="+919000000002",
            status="WON",
            source="MANUAL",
            assigned_to=1,
            created_at=now - timedelta(days=45),
            updated_at=now - timedelta(days=2),
        )
        # Recent lead converted inside the period.
        recent_conversion = Lead(
            name="Recent Lead Converted In Window",
            phone="+919000000003",
            status="WON",
            source="MANUAL",
            assigned_to=1,
            created_at=now - timedelta(days=3),
            updated_at=now - timedelta(days=1),
        )
        # Legacy lead with no status history: the handoff timestamp dates it.
        handoff_conversion = Lead(
            name="Handoff Converted In Window",
            phone="+919000000004",
            status="CONVERTED_TO_SUPPORT",
            source="MANUAL",
            assigned_to=1,
            created_at=now - timedelta(days=60),
            updated_at=now - timedelta(days=4),
        )
        # Legacy lead with no history/handoff: updated_at is the fallback.
        fallback_conversion = Lead(
            name="Fallback Converted In Window",
            phone="+919000000005",
            status="CONVERTED",
            source="REFERRAL",
            assigned_to=1,
            created_at=now - timedelta(days=40),
            updated_at=now - timedelta(days=3),
        )
        recent_new_lead = Lead(
            name="Recent New Lead",
            phone="+919000000006",
            status="NEW LEAD",
            source="REFERRAL",
            assigned_to=1,
            created_at=now - timedelta(days=4),
            updated_at=now - timedelta(days=4),
        )
        db.add_all(
            [
                converted_before_window,
                old_lead_recent_conversion,
                recent_conversion,
                handoff_conversion,
                fallback_conversion,
                recent_new_lead,
            ]
        )
        db.flush()

        db.add_all(
            [
                # converted 40 days ago: outside LAST_30_DAYS
                LeadStatusHistory(
                    lead_id=converted_before_window.id,
                    old_status="PROPOSAL SENT",
                    new_status="WON",
                    changed_at=now - timedelta(days=40) - IST_OFFSET,
                ),
                LeadStatusHistory(
                    lead_id=old_lead_recent_conversion.id,
                    old_status="NEGOTIATION",
                    new_status="WON",
                    changed_at=now - timedelta(days=2) - IST_OFFSET,
                ),
                LeadStatusHistory(
                    lead_id=recent_conversion.id,
                    old_status="NEGOTIATION",
                    new_status="WON",
                    changed_at=now - timedelta(days=1) - IST_OFFSET,
                ),
            ]
        )

        customer = Customer(
            id=1,
            company_name="Handoff Customer",
            contact_name="Handoff Contact",
            phone="+919000000004",
            converted_from_lead=handoff_conversion.id,
        )
        db.add(customer)
        db.flush()
        db.add(
            SupportHandoff(
                lead_id=handoff_conversion.id,
                customer_id=customer.id,
                customer_name=customer.contact_name,
                won_at=now - timedelta(days=4) - IST_OFFSET,
            )
        )
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        self.db = self.Session()
        self.user = self.db.query(User).filter(User.id == 1).first()
        self.filters = InsightsFilters(preset="LAST_30_DAYS")

    def tearDown(self):
        self.db.close()

    def test_old_lead_converted_in_window_counts(self):
        dash = build_dashboard(self.db, self.user, self.filters)
        overview = dash["overview"]

        # Of the six fixtures only three convert inside the last 30 days:
        # the old lead, the recent lead and the handoff-dated legacy lead.
        # The fallback-dated lead also converts inside the window.
        self.assertEqual(overview["converted_leads"], 4)
        # Assigned leads stay a creation-date cohort and are therefore smaller
        # than the converted count: this is the exact scenario the old code
        # could not represent.
        self.assertEqual(overview["total_assigned_leads"], 2)
        self.assertGreater(
            overview["converted_leads"],
            overview["total_assigned_leads"],
            "Older converted leads must not be capped by the creation cohort",
        )

    def test_converted_drilldown_matches_kpi_and_includes_old_lead(self):
        dash = build_dashboard(self.db, self.user, self.filters)
        expected = dash["overview"]["converted_leads"]
        records = get_metric_records(
            self.db, self.user, self.filters, "converted_leads", limit=50
        )

        self.assertEqual(records["total"], expected)
        self.assertEqual(len(records["items"]), expected)
        names = {item["name"] for item in records["items"]}
        self.assertIn("Old Lead Converted In Window", names)
        self.assertNotIn("Lead Converted Before Window", names)
        self.assertTrue(all(item.get("converted_at") for item in records["items"]))

    def test_conversion_trend_uses_conversion_dates(self):
        dash = build_dashboard(self.db, self.user, self.filters)
        trend = dash["conversion_analytics"]["trend"]

        self.assertEqual(
            sum(point["converted_leads"] for point in trend),
            dash["overview"]["converted_leads"],
        )
        self.assertEqual(
            sum(point["new_leads"] for point in trend),
            dash["lead_analytics"]["new_leads"],
        )

    def test_employee_totals_include_old_cohort_conversions(self):
        dash = build_dashboard(self.db, self.user, self.filters)
        row = next(e for e in dash["employees"] if e["employee_id"] == 1)

        self.assertEqual(row["converted_leads"], 4)
        self.assertEqual(dash["team_totals"]["converted_leads"], 4)


if __name__ == "__main__":
    unittest.main()
