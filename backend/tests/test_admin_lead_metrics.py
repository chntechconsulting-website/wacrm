"""Admin department lead counts must agree with the Sales dashboard.

Regression coverage for the audit mismatch where the Admin Panel excluded
unassigned leads and only counted the literal statuses CONVERTED/WON, while
the dashboard used the canonical RevenueService definition (confirmed
invoices and all won/converted lead statuses).
"""

from __future__ import annotations

import os
import sys
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
from database import Base  # noqa: E402
from models.employee import Employee  # noqa: E402
from models.lead import Lead  # noqa: E402
from models.quotation import Quotation  # noqa: E402
from services.department_service import (  # noqa: E402
    get_company_statistics,
    get_department_statistics,
)


class AdminLeadMetricsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )
        self.db = self.Session()

        self.sales_exec = Employee(
            name="Sales Executive",
            email="sales.exec@example.com",
            username="sales.exec",
            role="SALES_EXECUTIVE",
            department="SALES",
            status="ACTIVE",
        )
        self.support_exec = Employee(
            name="Support Executive",
            email="support.exec@example.com",
            username="support.exec",
            role="SUPPORT_EXECUTIVE",
            department="SUPPORT",
            status="ACTIVE",
        )
        self.db.add_all([self.sales_exec, self.support_exec])
        self.db.commit()
        self.db.refresh(self.sales_exec)
        self.db.refresh(self.support_exec)

        self.assigned_open = Lead(
            name="Assigned Open",
            phone="9000000001",
            status="NEW",
            assigned_to=self.sales_exec.id,
        )
        self.assigned_won = Lead(
            name="Assigned Won",
            phone="9000000002",
            status="CONVERTED_TO_SUPPORT",
            assigned_to=self.sales_exec.id,
        )
        self.unassigned_open = Lead(
            name="Unassigned Open",
            phone="9000000003",
            status="NEW",
            assigned_to=None,
        )
        self.unassigned_invoiced = Lead(
            name="Unassigned Invoiced",
            phone="9000000004",
            status="NEW",
            assigned_to=None,
        )
        self.db.add_all([
            self.assigned_open,
            self.assigned_won,
            self.unassigned_open,
            self.unassigned_invoiced,
        ])
        self.db.commit()
        self.db.refresh(self.unassigned_invoiced)

        # A confirmed invoice makes the lead a won sale even though its status
        # is still NEW. This is the second conversion the old Admin count
        # missed.
        self.db.add(Quotation(
            doc_type="invoice",
            doc_number="CHN/INV/26/9001",
            customer_name="Unassigned Invoiced",
            lead_id=self.unassigned_invoiced.id,
            status="issued",
            payment_status="paid",
            grand_total=25000.0,
            amount_paid=25000.0,
        ))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_sales_scope_includes_unassigned_and_canonical_conversions(self):
        stats = get_department_statistics(self.db, "SALES")
        self.assertEqual(stats["leads"]["total"], 4)
        self.assertEqual(stats["leads"]["converted"], 2)
        self.assertEqual(stats["leads"]["open"], 2)

    def test_company_scope_matches_sales_for_these_leads(self):
        stats = get_company_statistics(self.db)
        self.assertEqual(stats["leads"]["total"], 4)
        self.assertEqual(stats["leads"]["converted"], 2)

    def test_support_scope_does_not_absorb_sales_unassigned_leads(self):
        stats = get_department_statistics(self.db, "SUPPORT")
        self.assertEqual(stats["leads"]["total"], 0)
        self.assertEqual(stats["leads"]["converted"], 0)


if __name__ == "__main__":
    unittest.main()
