"""Additive migration for the Proforma Payment Mode workflow.

Repeatable and non-destructive. It only adds nullable columns / indexes and
backfills the new lifecycle fields from existing Finance handoffs and payments.

1. ``finance_handoffs`` gains the payment-mode verification columns:
   finance_verification_status, finance_verified_by_id, finance_verified_at,
   payment_reference, payment_link, payment_link_status, payment_link_sent_at,
   payment_link_error, support_conversion_status, clarification_reason,
   rejection_reason and submitted_at.
2. ``payments`` gains ``proforma_id`` so a gateway/Finance payment can be
   associated with the exact Proforma instead of relying on the invoice link.
3. Existing handoffs are backfilled:
   * PAID -> finance_verification_status VERIFIED, support_conversion_status READY
   * converted Leads -> support_conversion_status CONVERTED
   * everything else -> AWAITING_PAYMENT / PENDING
4. Existing payments are linked to their Proforma when the invoice_id or the
   Finance handoff already identifies one.

No customer, quotation, employee, workflow row or payment is created, deleted,
re-priced or re-assigned by this script.
"""

import os
import sys

# Ensure backend root is on Python sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import inspect, text

from database import SessionLocal, engine

FINANCE_HANDOFF_COLUMNS = (
    ("finance_verification_status", "VARCHAR(50) NULL"),
    ("finance_verified_by_id", "INT NULL"),
    ("finance_verified_at", "DATETIME NULL"),
    ("payment_reference", "VARCHAR(150) NULL"),
    ("payment_link", "VARCHAR(500) NULL"),
    ("payment_link_status", "VARCHAR(30) NULL"),
    ("payment_link_sent_at", "DATETIME NULL"),
    ("payment_link_error", "TEXT NULL"),
    ("support_conversion_status", "VARCHAR(50) NULL"),
    ("clarification_reason", "TEXT NULL"),
    ("rejection_reason", "TEXT NULL"),
    ("submitted_at", "DATETIME NULL"),
    ("payment_proof_url", "VARCHAR(500) NULL"),
)

PAYMENT_COLUMNS = (
    ("proforma_id", "INT NULL"),
)


def _table_exists(inspector, table_name):
    return table_name in inspector.get_table_names()


def _column_names(inspector, table_name):
    return {column["name"] for column in inspector.get_columns(table_name)}


def _index_names(inspector, table_name):
    return {index["name"] for index in inspector.get_indexes(table_name)}


def _add_columns(inspector, table_name, columns):
    existing = _column_names(inspector, table_name)
    added = []
    with engine.begin() as connection:
        for name, definition in columns:
            if name in existing:
                continue
            connection.execute(
                text(f"ALTER TABLE {table_name} ADD COLUMN {name} {definition}")
            )
            added.append(name)
    return added


def _add_index(table_name, index_name, column_name):
    inspector = inspect(engine)
    if index_name in _index_names(inspector, table_name):
        return False
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    f"CREATE INDEX {index_name} ON {table_name} ({column_name})"
                )
            )
        return True
    except Exception as exc:  # pragma: no cover - defensive on legacy engines
        print(f"  ! Could not create index {index_name}: {exc}")
        return False


def _is_paid(value):
    key = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    return key in {
        "PAID",
        "PAYMENT_RECEIVED",
        "RECEIVED",
        "SUCCESS",
        "SUCCEEDED",
        "CONFIRMED",
        "COMPLETED",
        "SETTLED",
    }


def _is_converted(value):
    key = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    return key in {"CONVERTED_TO_SUPPORT", "CONVERTED"}


def _backfill_handoffs():
    from models.lead import Lead
    from models.workflow import FinanceHandoff

    db = SessionLocal()
    try:
        handoffs = db.query(FinanceHandoff).all()
        updated = 0
        for handoff in handoffs:
            paid = _is_paid(handoff.status) or _is_paid(handoff.payment_status)
            lead = (
                db.query(Lead).filter(Lead.id == handoff.lead_id).first()
                if handoff.lead_id
                else None
            )
            converted = bool(lead and _is_converted(lead.status))

            if not handoff.finance_verification_status:
                handoff.finance_verification_status = (
                    "VERIFIED" if paid else "AWAITING_PAYMENT"
                )
                updated += 1
            if not handoff.support_conversion_status:
                handoff.support_conversion_status = (
                    "CONVERTED"
                    if converted
                    else ("READY" if paid else "PENDING")
                )
                updated += 1
            elif converted and handoff.support_conversion_status != "CONVERTED":
                handoff.support_conversion_status = "CONVERTED"
                updated += 1
            if not handoff.payment_reference and handoff.bank_reference:
                handoff.payment_reference = handoff.bank_reference
                updated += 1
            if not handoff.submitted_at and handoff.created_at:
                handoff.submitted_at = handoff.created_at
                updated += 1
        db.commit()
        print(f"Backfilled {updated} Finance handoff field(s).")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _backfill_payments():
    from models.finance import Payment
    from models.quotation import Quotation
    from models.workflow import FinanceHandoff

    db = SessionLocal()
    try:
        payments = (
            db.query(Payment)
            .filter(Payment.proforma_id.is_(None))
            .all()
        )
        updated = 0
        for payment in payments:
            proforma_id = None
            if payment.invoice_id:
                document = (
                    db.query(Quotation)
                    .filter(Quotation.id == payment.invoice_id)
                    .first()
                )
                if document and document.doc_type == "proforma":
                    proforma_id = document.id
            if not proforma_id and payment.finance_handoff_id:
                handoff = (
                    db.query(FinanceHandoff)
                    .filter(FinanceHandoff.id == payment.finance_handoff_id)
                    .first()
                )
                if handoff and handoff.proforma_id:
                    proforma_id = handoff.proforma_id
            if proforma_id:
                payment.proforma_id = proforma_id
                updated += 1
        db.commit()
        print(f"Linked {updated} payment(s) to their Proforma.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run_migration():
    inspector = inspect(engine)
    if not _table_exists(inspector, "finance_handoffs"):
        raise RuntimeError("finance_handoffs table does not exist.")
    if not _table_exists(inspector, "payments"):
        raise RuntimeError("payments table does not exist.")

    added = _add_columns(
        inspector, "finance_handoffs", FINANCE_HANDOFF_COLUMNS
    )
    print(
        "finance_handoffs: "
        + (f"added {', '.join(added)}" if added else "already up to date")
    )

    added = _add_columns(inspector, "payments", PAYMENT_COLUMNS)
    print(
        "payments: "
        + (f"added {', '.join(added)}" if added else "already up to date")
    )

    if _add_index(
        "finance_handoffs",
        "ix_finance_handoffs_finance_verified_by_id",
        "finance_verified_by_id",
    ):
        print("Added index ix_finance_handoffs_finance_verified_by_id.")
    if _add_index(
        "payments", "ix_payments_proforma_id", "proforma_id"
    ):
        print("Added index ix_payments_proforma_id.")

    _backfill_handoffs()
    _backfill_payments()
    print("Proforma Payment Mode migration applied successfully.")


if __name__ == "__main__":
    run_migration()
