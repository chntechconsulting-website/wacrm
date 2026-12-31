"""
Unified Revenue Service for Wa CRM.
Enforces strict revenue recognition and deduplication business logic:
1. Total Revenue: Only actual sales marked as 'Won' or 'Closed Won'.
   - Final confirmed sales/deal amount linked to the company.
   - Quotation amounts (doc_type='quotation'), draft quotations, pending deals, or lost deals are EXCLUDED.
   - Count each won sale only once.
   - When a won deal amount is edited, recalculates accurately.
   - If a won deal is changed to Lost or reopened, removes its amount from won revenue.
2. Deduplication Priority:
   - Primary: Confirmed Invoices (doc_type='invoice', status in ['issued', 'paid'], payment_status in ['paid', 'partial'], status != 'cancelled').
   - Secondary: Deals/Leads marked WON (Lead.status in ['WON', 'CONVERTED', 'CLOSED WON', 'Closed Won'] or FinanceHandoff).
   - If a deal has both a confirmed invoice and a WON lead/handoff, the invoice amount takes precedence and is counted ONLY ONCE.
3. Target & Achievement:
   - Achievement (%) = (Won Sales Revenue / Assigned Target) * 100
   - Remaining Target = MAX(0, Assigned Target - Won Sales Revenue)
"""

from typing import List, Dict, Any, Optional, Tuple, Set
from datetime import datetime, date, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import or_, func, desc, select

from models.lead import Lead
from models.quotation import Quotation
from models.workflow import FinanceHandoff, SupportHandoff
from models.employee import Employee
from models.customer import Customer
from models.sales_target import SalesTarget
from services.upsell_service import is_upsell_document
from utils.document_status import invoice_document_status


WON_LEAD_STATUSES = {
    "WON",
    "CONVERTED",
    "CLOSED WON",
    "CLOSED_WON",
    "CONVERTED_TO_SUPPORT",
    "CONVERTED TO SUPPORT",
    "CONVERTED-TO-SUPPORT",
}


def is_lead_won(status_str: Optional[str]) -> bool:
    if not status_str:
        return False
    return status_str.strip().upper() in WON_LEAD_STATUSES


class RevenueService:

    @staticmethod
    def get_won_sales_transactions(
        db: Session,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        period_year: Optional[int] = None,
        period_month: Optional[int] = None,
        period_type: str = "monthly",
        salesperson_id: Optional[int] = None,
        employee_ids_filter: Optional[List[int]] = None,
        include_unassigned: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Gathers all confirmed won sales transactions across Invoices, Finance Handoffs, and Won Leads.
        Strictly prevents double counting:
        - If an invoice is linked to a lead_id, the lead is not counted separately.
        - If a finance handoff is linked to a lead_id, it is deduplicated against any invoice or lead record.
        - Quotations (doc_type='quotation') and unclosed proformas are strictly excluded.

        When ``include_unassigned`` is True, confirmed invoices/leads that carry no
        resolvable salesperson are retained for company-wide totals instead of being
        discarded by the employee roster filter. They are never attributed to a
        salesperson, so per-employee rankings stay accurate. Personal/own-scope
        reports must leave this False.
        """
        # Business Development revenue is reported only from the BD dashboard.
        # It must never inflate Sales invoices, won-lead totals or finance
        # handoffs, including unattributed company-wide totals.
        bd_lead_ids = select(Lead.id).where(
            Lead.department_id == "BUSINESS_DEVELOPMENT"
        )
        non_bd_lead_filter = or_(
            Lead.department_id.is_(None),
            Lead.department_id != "BUSINESS_DEVELOPMENT",
        )

        # 1. Fetch all confirmed invoices
        inv_query = db.query(Quotation).filter(
            Quotation.doc_type == "invoice",
            Quotation.status.in_(["issued", "paid"]),
            Quotation.payment_status.in_(["paid", "partial"]),
            Quotation.status != "cancelled",
            or_(
                Quotation.lead_id.is_(None),
                ~Quotation.lead_id.in_(bd_lead_ids),
            ),
        )
        invoices = inv_query.all()

        # 2. Fetch all leads that are WON or CONVERTED
        won_leads = db.query(Lead).filter(
            func.upper(Lead.status).in_(list(WON_LEAD_STATUSES)),
            non_bd_lead_filter,
        ).all()

        # 3. Fetch finance handoffs
        handoffs = db.query(FinanceHandoff).filter(
            FinanceHandoff.status != "CANCELLED",
            FinanceHandoff.status != "REJECTED",
            or_(
                FinanceHandoff.lead_id.is_(None),
                ~FinanceHandoff.lead_id.in_(bd_lead_ids),
            ),
        ).all()

        # Map active employees
        all_emps = {e.id: e for e in db.query(Employee).all()}
        all_custs = {c.id: c for c in db.query(Customer).all()}

        # Additional-purchase (upsell) Finance handoffs belong to a separate
        # Proforma on the same lead. They must never override the original
        # deal's handoff/salesperson attribution. Keep all handoffs indexed by
        # Proforma so an upsell invoice can still find its own handoff.
        handoff_doc_ids = {
            doc_id
            for handoff in handoffs
            for doc_id in (handoff.proforma_id, handoff.quotation_id)
            if doc_id
        }
        upsell_handoff_doc_ids: Set[int] = set()
        if handoff_doc_ids:
            upsell_handoff_doc_ids = {
                row.id
                for row in db.query(Quotation.id, Quotation.is_upsell)
                .filter(Quotation.id.in_(handoff_doc_ids))
                .all()
                if row.is_upsell
            }
        handoff_by_lead = {}
        handoff_by_proforma: Dict[int, FinanceHandoff] = {}
        handoff_by_invoice_number: Dict[str, FinanceHandoff] = {}
        for handoff in handoffs:
            is_upsell_handoff = (
                handoff.proforma_id in upsell_handoff_doc_ids
                or handoff.quotation_id in upsell_handoff_doc_ids
            )
            if handoff.proforma_id:
                handoff_by_proforma.setdefault(handoff.proforma_id, handoff)
            if handoff.invoice_number:
                handoff_by_invoice_number.setdefault(
                    handoff.invoice_number, handoff
                )
            if handoff.lead_id and not is_upsell_handoff:
                handoff_by_lead[handoff.lead_id] = handoff

        # Batch-load leads referenced by invoices. The previous loop issued one
        # SELECT per invoice, which made dashboard/report latency grow with the
        # number of confirmed invoices.
        invoice_lead_ids = {inv.lead_id for inv in invoices if inv.lead_id}
        invoice_lead_map = {}
        if invoice_lead_ids:
            invoice_lead_map = {
                lead.id: lead
                for lead in db.query(Lead).filter(Lead.id.in_(invoice_lead_ids)).all()
            }

        # Batch-load support handoffs for won leads. They are only consulted
        # when the finance handoff and lead carry no known amount, but loading
        # them once avoids a query per such lead.
        won_lead_ids = [lead.id for lead in won_leads]
        support_handoff_by_lead = {}
        if won_lead_ids:
            for sup in (
                db.query(SupportHandoff)
                .filter(SupportHandoff.lead_id.in_(won_lead_ids))
                .order_by(SupportHandoff.id.desc())
                .all()
            ):
                support_handoff_by_lead.setdefault(sup.lead_id, sup)

        transactions: List[Dict[str, Any]] = []
        seen_lead_ids: Set[int] = set()

        # Upsell revenue must be attributed to a Sales employee. Admin/Finance
        # captured documents must not be dropped by the Sales roster filter;
        # they inherit the original purchase's Sales owner instead.
        sales_roster_ids: Set[int] = set()
        if any(is_upsell_document(invoice) for invoice in invoices):
            from services.hierarchy_service import get_sales_roster_employee_ids

            sales_roster_ids = set(get_sales_roster_employee_ids(db))

        # Step A: Process Confirmed Invoices
        for inv in invoices:
            dt = inv.issue_date or inv.created_at or datetime.min
            if not RevenueService._matches_date_filter(dt, start_date, end_date, period_year, period_month, period_type):
                continue

            lead_id = inv.lead_id
            customer_id = inv.customer_id
            lead_obj = invoice_lead_map.get(lead_id) if lead_id else None
            # A won deal is often handed to Support for onboarding, which moves
            # the lead's current owner out of Sales. The finance handoff keeps
            # the salesperson who actually closed the deal, so use that for
            # revenue attribution before the current lead owner.
            is_upsell_invoice = is_upsell_document(inv)
            emp_id = None
            if is_upsell_invoice:
                own_handoff = None
                if inv.source_quotation_id:
                    own_handoff = handoff_by_proforma.get(
                        inv.source_quotation_id
                    )
                if own_handoff is None and inv.doc_number:
                    own_handoff = handoff_by_invoice_number.get(inv.doc_number)
                base_handoff = handoff_by_lead.get(lead_id) if lead_id else None
                # Prefer the upsell's own Sales-attributed handoff, then inherit
                # the original deal's Sales owner. Non-Sales captures (Admin,
                # Finance, Support) are ignored so the upsell cannot disappear
                # from Sales reports just because Finance/Admin recorded it.
                for candidate in (
                    own_handoff.sales_employee_id if own_handoff else None,
                    base_handoff.sales_employee_id if base_handoff else None,
                    inv.assigned_to,
                    inv.created_by,
                    lead_obj.assigned_to if lead_obj else None,
                ):
                    if candidate and candidate in sales_roster_ids:
                        emp_id = candidate
                        break
                if (
                    emp_id is None
                    and inv.prepared_by
                    and inv.prepared_by.strip()
                ):
                    prepared = inv.prepared_by.strip().lower()
                    for eid in sales_roster_ids:
                        employee = all_emps.get(eid)
                        if (
                            employee
                            and employee.name
                            and (
                                employee.name.lower() in prepared
                                or prepared in employee.name.lower()
                            )
                        ):
                            emp_id = eid
                            break
            else:
                lead_handoff = handoff_by_lead.get(lead_id) if lead_id else None
                # Attribute salesperson
                if lead_handoff and lead_handoff.sales_employee_id in all_emps:
                    emp_id = lead_handoff.sales_employee_id
                elif inv.assigned_to and inv.assigned_to in all_emps:
                    emp_id = inv.assigned_to
                elif inv.created_by and inv.created_by in all_emps:
                    emp_id = inv.created_by
                elif lead_obj and lead_obj.assigned_to in all_emps:
                    emp_id = lead_obj.assigned_to
                elif inv.prepared_by:
                    for eid, e in all_emps.items():
                        if e.name and (e.name.lower() in inv.prepared_by.lower() or inv.prepared_by.lower() in e.name.lower()):
                            emp_id = eid
                            break

            # Check filters
            if salesperson_id and salesperson_id > 0 and emp_id != salesperson_id:
                continue
            if employee_ids_filter is not None:
                if emp_id is None:
                    if not include_unassigned:
                        continue
                elif emp_id not in employee_ids_filter:
                    continue

            # Amount
            amt = float(inv.grand_total or 0.0)
            collected = float(inv.amount_paid or 0.0)
            comp_name = inv.company_name or inv.customer_name or (all_custs.get(customer_id).company_name if customer_id in all_custs else None) or (lead_obj.company if lead_obj else None) or "Valued Customer"

            # Lead source
            source = (lead_obj.source if lead_obj else None) or "Direct"

            transactions.append({
                "deal_key": (
                    f"upsell_invoice_{inv.id}"
                    if is_upsell_invoice
                    else (f"lead_{lead_id}" if lead_id else f"invoice_{inv.id}")
                ),
                "invoice_id": inv.id,
                "lead_id": lead_id,
                "customer_id": customer_id,
                "customer_name": inv.customer_name or (lead_obj.name if lead_obj else "Customer"),
                "company_name": comp_name,
                "deal_name": f"{inv.doc_number or 'Invoice'} (Confirmed Tax Invoice)",
                "amount": amt,
                "collected_amount": collected,
                "salesperson_id": emp_id,
                "salesperson_name": all_emps[emp_id].name if emp_id and emp_id in all_emps else (inv.prepared_by or "Sales Executive"),
                "source": source,
                "date": dt,
                "status": "Won",
                "document_status": invoice_document_status(inv),
                "doc_type": "invoice",
                "origin": "INVOICE",
                "is_upsell": is_upsell_invoice,
                "parent_quotation_id": getattr(inv, "parent_quotation_id", None),
                "upsell_added_licences": getattr(inv, "upsell_added_licences", None),
            })

            if lead_id and not is_upsell_invoice:
                # A zero-value invoice is not a sale, so it must not hide a
                # genuine won lead. Only invoices that represent money claim
                # the lead for deduplication. Upsell invoices are additional
                # purchases on an existing deal and never hide the base sale.
                if amt > 0 or collected > 0:
                    seen_lead_ids.add(lead_id)

        # Step B: Process Won Leads / Finance Handoffs not already counted via confirmed invoice
        for lead in won_leads:
            if lead.id in seen_lead_ids:
                continue

            handoff = handoff_by_lead.get(lead.id)
            # Determine won date
            dt = (handoff.created_at if handoff else None) or lead.updated_at or lead.created_at or datetime.min
            if not RevenueService._matches_date_filter(dt, start_date, end_date, period_year, period_month, period_type):
                continue

            # Salesperson. Prefer the closer captured on the finance handoff:
            # the lead may since have been handed to Support for onboarding,
            # but the Sales conversion still belongs to the salesperson who won
            # the deal. Fall back to the current lead owner when no handoff
            # salesperson is recorded.
            emp_id = None
            if handoff and handoff.sales_employee_id in all_emps:
                emp_id = handoff.sales_employee_id
            if emp_id is None:
                emp_id = lead.assigned_to

            if salesperson_id and salesperson_id > 0 and emp_id != salesperson_id:
                continue
            if employee_ids_filter is not None:
                if emp_id is None:
                    if not include_unassigned:
                        continue
                elif emp_id not in employee_ids_filter:
                    continue

            # Amount determination: confirmed handoff final_amount or lead.quotetask_quotation_amount
            amt = 0.0
            if handoff and handoff.final_amount and float(handoff.final_amount) > 0:
                amt = float(handoff.final_amount)
            elif lead.quotetask_quotation_amount and float(lead.quotetask_quotation_amount) > 0:
                amt = float(lead.quotetask_quotation_amount)

            # If amount is still 0, check linked support handoff
            if amt <= 0:
                sup = support_handoff_by_lead.get(lead.id)
                if sup and sup.total_deal_amount:
                    amt = float(sup.total_deal_amount)

            collected = float(handoff.paid_amount or 0.0) if handoff else (amt if is_lead_won(lead.status) and getattr(lead, 'quotetask_quotation_status', None) == 'PAID' else 0.0)
            comp_name = (handoff.company_name if handoff else None) or lead.company or lead.name or "Valued Customer"
            customer_name = (handoff.customer_name if handoff else None) or lead.name
            sp_name = all_emps[emp_id].name if emp_id and emp_id in all_emps else (handoff.sales_employee_name if handoff else "Sales Executive")

            transactions.append({
                "deal_key": f"lead_{lead.id}",
                "invoice_id": None,
                "lead_id": lead.id,
                "customer_id": handoff.customer_id if handoff else None,
                "customer_name": customer_name,
                "company_name": comp_name,
                "deal_name": f"Deal #{lead.id} - {comp_name} (Won Deal)",
                "amount": amt,
                "collected_amount": collected,
                "salesperson_id": emp_id,
                "salesperson_name": sp_name,
                "source": lead.source or "Direct",
                "date": dt,
                "status": "Won",
                "doc_type": "deal",
                "origin": "LEAD_WON",
                "is_upsell": False,
                "parent_quotation_id": None,
                "upsell_added_licences": None,
            })
            seen_lead_ids.add(lead.id)

        return transactions

    @staticmethod
    def is_countable_sale(transaction: Dict[str, Any]) -> bool:
        """Return True when a won transaction counts as a conversion.

        A zero-value paid invoice is not a sale or a payment and must never
        inflate conversion, transaction or payment counters. Won leads stay
        countable even when their amount is still unknown, because they are
        genuine lead conversions rather than billing documents.
        """
        if transaction.get("origin") == "LEAD_WON":
            return True
        return (
            float(transaction.get("amount") or 0.0) > 0
            or float(transaction.get("collected_amount") or 0.0) > 0
        )

    @staticmethod
    def get_sales_summary(
        db: Session,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        period_year: Optional[int] = None,
        period_month: Optional[int] = None,
        period_type: str = "monthly",
        salesperson_id: Optional[int] = None,
        employee_ids_filter: Optional[List[int]] = None,
        include_unassigned: bool = False
    ) -> Dict[str, Any]:
        """Single source of truth for Sales KPI counts and revenue.

        The same deduplicated transaction set powers the Sales dashboard,
        Sales Overview, Sales Revenue report and target achievement APIs.
        ``converted_count`` counts unique won deals (confirmed invoices plus
        won leads that do not already have an invoice). ``sales_transactions``
        and payment/revenue totals exclude zero-value documents.
        """
        transactions = RevenueService.get_won_sales_transactions(
            db=db,
            start_date=start_date,
            end_date=end_date,
            period_year=period_year,
            period_month=period_month,
            period_type=period_type,
            salesperson_id=salesperson_id,
            employee_ids_filter=employee_ids_filter,
            include_unassigned=include_unassigned,
        )

        converted_transactions = [
            transaction
            for transaction in transactions
            if RevenueService.is_countable_sale(transaction)
        ]
        revenue_transactions = [
            transaction
            for transaction in transactions
            if float(transaction.get("amount") or 0.0) > 0
            or float(transaction.get("collected_amount") or 0.0) > 0
        ]
        upsell_transactions = [
            transaction
            for transaction in transactions
            if transaction.get("is_upsell")
        ]
        upsell_revenue_transactions = [
            transaction
            for transaction in revenue_transactions
            if transaction.get("is_upsell")
        ]
        upsell_converted_transactions = [
            transaction
            for transaction in converted_transactions
            if transaction.get("is_upsell")
        ]

        return {
            "transactions": transactions,
            "converted_transactions": converted_transactions,
            "revenue_transactions": revenue_transactions,
            "upsell_transactions": upsell_transactions,
            "upsell_revenue_transactions": upsell_revenue_transactions,
            "converted_count": len(converted_transactions),
            "sales_transactions_count": len(revenue_transactions),
            "successful_payments_count": sum(
                1
                for transaction in revenue_transactions
                if float(transaction.get("collected_amount") or 0.0) > 0
            ),
            "total_revenue": sum(
                float(transaction.get("amount") or 0.0)
                for transaction in revenue_transactions
            ),
            "collected_revenue": sum(
                float(transaction.get("collected_amount") or 0.0)
                for transaction in revenue_transactions
            ),
            "upsell_revenue": sum(
                float(transaction.get("amount") or 0.0)
                for transaction in upsell_revenue_transactions
            ),
            "upsell_collected_revenue": sum(
                float(transaction.get("collected_amount") or 0.0)
                for transaction in upsell_revenue_transactions
            ),
            "upsell_transactions_count": len(upsell_transactions),
            "upsell_deals_count": len(upsell_converted_transactions),
            "upsell_payments_count": sum(
                1
                for transaction in upsell_revenue_transactions
                if float(transaction.get("collected_amount") or 0.0) > 0
            ),
        }

    @staticmethod
    def _matches_date_filter(
        dt: datetime,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        period_year: Optional[int],
        period_month: Optional[int],
        period_type: str
    ) -> bool:
        if not dt or dt == datetime.min:
            return True

        if start_date and dt < start_date:
            return False
        if end_date and dt >= end_date:
            return False

        if period_year:
            if dt.year != period_year:
                return False
            if period_type == "monthly" and period_month is not None:
                if dt.month != period_month:
                    return False
            elif period_type == "quarterly" and period_month is not None:
                q = (dt.month - 1) // 3 + 1
                if q != period_month:
                    return False

        return True
