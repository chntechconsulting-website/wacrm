import re
from typing import Optional, Any
from sqlalchemy import or_, desc, func
from sqlalchemy.orm import Session
from models.lead import Lead
from models.customer import Customer
import logging

logger = logging.getLogger("phone_utils")

# Pragmatic email validation used for duplicate detection.  A value must look
# like a real address before it is allowed to match an existing lead; strings
# such as "", "-", "N/A", "None" or a stray "@" are treated as "no email".
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

def normalize_email(email: Optional[Any]) -> str:
    """
    Return a trimmed, lowercase email address when it is valid.
    Returns "" for empty or malformed values so they can never trigger a
    duplicate/re-inquiry match.
    """
    if not email:
        return ""
    clean = str(email).strip().lower()
    if not clean or len(clean) > 254:
        return ""
    return clean if EMAIL_REGEX.match(clean) else ""

def normalize_phone(phone: Optional[Any]) -> str:
    """
    Standardize Indian and international phone numbers into a clean 10-digit format
    (or clean numeric digits if length != 10).
    Strips spaces, plus, hyphens, parentheses, country code +91 / 91, and leading zero trunk prefixes.
    """
    if not phone:
        return ""
    # Extract only digits
    cleaned = "".join(filter(str.isdigit, str(phone)))
    if not cleaned:
        return ""
    
    # Handle Indian numbers:
    # 12 digits starting with 91 -> last 10 digits
    if len(cleaned) == 12 and cleaned.startswith("91"):
        cleaned = cleaned[2:]
    # 11 digits starting with 0 -> last 10 digits
    elif len(cleaned) == 11 and cleaned.startswith("0"):
        cleaned = cleaned[1:]
    # More than 10 digits starting with 91
    elif len(cleaned) > 10 and cleaned.startswith("91"):
        cleaned = cleaned[-10:]
    elif len(cleaned) > 10:
        cleaned = cleaned[-10:]
        
    return cleaned

def sql_strip_phone(column):
    """
    Returns a SQL expression that strips common formatting characters:
    spaces, dashes, plus signs, brackets, and periods.
    """
    expr = func.replace(column, " ", "")
    expr = func.replace(expr, "-", "")
    expr = func.replace(expr, "+", "")
    expr = func.replace(expr, "(", "")
    expr = func.replace(expr, ")", "")
    expr = func.replace(expr, ".", "")
    return expr

def find_existing_lead_by_phone(
    db: Session,
    raw_phone: Optional[Any],
    exclude_lead_ids: Optional[Any] = None,
    department_id: Optional[Any] = None,
) -> Optional[Lead]:
    """
    Robust database search for an existing Lead using normalized phone numbers.
    Handles any spacing or prefix formatting (+91, 0, spaces, dashes) in both
    the incoming query and the database columns (phone, whatsapp_number).

    ``exclude_lead_ids`` lets a caller ignore leads that were created in the
    current batch (e.g. earlier rows of the same Excel import), so a file can
    never re-classify its own freshly-created rows as re-inquiries.

    ``department_id`` keeps re-inquiry matching inside one department. When it
    is ``BUSINESS_DEVELOPMENT`` only BD leads match; any other value restricts
    matching to non-BD leads so a BD enquiry can never attach to a Sales lead
    (or vice versa).
    """
    clean = normalize_phone(raw_phone)
    if not clean or len(clean) < 7:
        return None

    clean_lead_phone = sql_strip_phone(Lead.phone)
    clean_lead_wa = sql_strip_phone(Lead.whatsapp_number)

    # 1. SQL query using stripped columns to find candidates
    query = db.query(Lead).filter(
        or_(
            clean_lead_phone.like(f"%{clean}%"),
            clean_lead_wa.like(f"%{clean}%")
        )
    )
    if exclude_lead_ids:
        query = query.filter(~Lead.id.in_(list(exclude_lead_ids)))
    if department_id is not None:
        if str(department_id).strip().upper() in ("BUSINESS_DEVELOPMENT", "BD"):
            query = query.filter(Lead.department_id == "BUSINESS_DEVELOPMENT")
        else:
            query = query.filter(
                or_(
                    Lead.department_id.is_(None),
                    Lead.department_id != "BUSINESS_DEVELOPMENT",
                )
            )
    candidates = query.order_by(desc(Lead.id)).all()

    # 2. Strict python verification to guarantee exact 10-digit match
    for lead in candidates:
        if normalize_phone(lead.phone) == clean or normalize_phone(lead.whatsapp_number) == clean:
            return lead

    # 3. Fallback: if lead was entered with extra trunk prefix or suffix, check last 10 digits
    if len(clean) >= 10:
        ten_digit = clean[-10:]
        for lead in candidates:
            lp = normalize_phone(lead.phone)
            lwa = normalize_phone(lead.whatsapp_number)
            if (lp and lp[-10:] == ten_digit) or (lwa and lwa[-10:] == ten_digit):
                return lead

    return None

def find_existing_customer_by_phone(
    db: Session,
    raw_phone: Optional[Any],
    department_id: Optional[Any] = None,
) -> Optional[Customer]:
    """
    Robust database search for an existing Customer using normalized phone numbers.

    ``department_id`` optionally restricts the customer to one department by
    checking the lead it was converted from.
    """
    clean = normalize_phone(raw_phone)
    if not clean or len(clean) < 7:
        return None

    clean_cust_phone = sql_strip_phone(Customer.phone)
    candidates = db.query(Customer).filter(
        clean_cust_phone.like(f"%{clean}%")
    ).order_by(desc(Customer.id)).all()

    bd_scope = None
    if department_id is not None:
        bd_scope = str(department_id).strip().upper() in (
            "BUSINESS_DEVELOPMENT",
            "BD",
        )

    def _matches_department(customer: Customer) -> bool:
        if bd_scope is None or not customer.converted_from_lead:
            return True
        lead_department = (
            db.query(Lead.department_id)
            .filter(Lead.id == customer.converted_from_lead)
            .scalar()
        )
        is_bd_lead = (
            str(lead_department or "").strip().upper()
            in ("BUSINESS_DEVELOPMENT", "BD")
        )
        return is_bd_lead == bd_scope

    for cust in candidates:
        if normalize_phone(cust.phone) == clean and _matches_department(cust):
            return cust

    if len(clean) >= 10:
        ten_digit = clean[-10:]
        for cust in candidates:
            cp = normalize_phone(cust.phone)
            if (
                cp and cp[-10:] == ten_digit
                and _matches_department(cust)
            ):
                return cust

    return None
