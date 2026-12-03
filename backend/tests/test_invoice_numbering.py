"""Invoice numbering must follow the yearly document series, not row ids.

Regression coverage for the bug where earlier quotation/proforma rows pushed
the first invoice of a fresh series to ``0002``. The generator now scans the
existing ``CHN/INV/YY/NNNN`` numbers for the current year and continues from
the highest one.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
from database import Base  # noqa: E402
from models.quotation import Quotation  # noqa: E402
from services.finance_service import FinanceService  # noqa: E402


class InvoiceNumberingTests(unittest.TestCase):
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
        self.year_suffix = datetime.utcnow().strftime("%y")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _add_document(self, doc_number, doc_type="invoice"):
        document = Quotation(
            doc_type=doc_type,
            doc_number=doc_number,
            customer_name="Numbering Fixture",
        )
        self.db.add(document)
        self.db.commit()
        return document

    def _generate(self, **overrides):
        data = {
            "customer_name": "Numbering Client",
            "line_items": [{"qty": 1, "rate": 1000}],
            "amount_paid": 0,
        }
        data.update(overrides)
        return FinanceService.generate_invoice(self.db, data)

    def test_first_invoice_starts_at_0001_despite_earlier_documents(self):
        # Earlier quotation/proforma rows used to drive the sequence by id.
        self._add_document(f"CHN/QUO/{self.year_suffix}/0001", "quotation")
        self._add_document(f"CHN/PRO/{self.year_suffix}/0001", "proforma")

        invoice = self._generate()
        self.assertEqual(
            invoice.doc_number, f"CHN/INV/{self.year_suffix}/0001"
        )

    def test_sequence_continues_from_the_highest_existing_invoice(self):
        self._add_document(f"CHN/INV/{self.year_suffix}/0003")
        self._add_document(f"CHN/INV/{self.year_suffix}/0007")
        # Other years and non-numeric tails must not affect this year.
        self._add_document("CHN/INV/25/0099")
        self._add_document(f"CHN/INV/{self.year_suffix}/NOTE")

        invoice = self._generate()
        self.assertEqual(
            invoice.doc_number, f"CHN/INV/{self.year_suffix}/0008"
        )

    def test_consecutive_invoices_do_not_collide(self):
        first = self._generate()
        second = self._generate()

        self.assertEqual(
            first.doc_number, f"CHN/INV/{self.year_suffix}/0001"
        )
        self.assertEqual(
            second.doc_number, f"CHN/INV/{self.year_suffix}/0002"
        )

    def test_explicit_invoice_number_is_preserved(self):
        explicit = f"CHN/INV/{self.year_suffix}/PM01"
        invoice = self._generate(invoice_number=explicit)
        self.assertEqual(invoice.doc_number, explicit)


if __name__ == "__main__":
    unittest.main()
