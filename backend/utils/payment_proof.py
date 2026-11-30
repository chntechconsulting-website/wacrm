"""Finance payment-proof attachment helpers.

Payment proofs are uploaded by Finance from the payment confirmation modal and
stored under the existing ``/uploads`` static root. Keeping the URL prefix in a
small shared module lets the upload endpoint and the confirmation service agree
on what a valid proof URL looks like without importing each other.
"""

FINANCE_PAYMENT_PROOF_DIR = "finance_payment_proofs"
FINANCE_PAYMENT_PROOF_URL_PREFIX = f"/uploads/{FINANCE_PAYMENT_PROOF_DIR}/"


def is_valid_finance_payment_proof_url(value: str) -> bool:
    """Return True for a URL produced by the Finance proof upload endpoint."""
    return bool(value) and str(value).startswith(FINANCE_PAYMENT_PROOF_URL_PREFIX)
