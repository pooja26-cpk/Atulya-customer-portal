import frappe
from frappe.utils import flt

ALLOWED = ("Sales Invoice", "Sales Order", "Journal Entry")


def create_or_get_payment_url(dt, dn, customer):
    """Return a Razorpay checkout URL for a customer's own invoice/order.
    Reuses an open Payment Request if one already exists."""
    if dt not in ALLOWED or not dn:
        frappe.throw("Invalid request.")

    if dt == "Journal Entry":
        return _create_or_get_journal_entry_payment_url(dn, customer)

    doc = frappe.get_doc(dt, dn)
    if doc.customer != customer or doc.docstatus != 1:
        frappe.throw("Not permitted", frappe.PermissionError)

    if dt == "Sales Invoice":
        due = flt(doc.outstanding_amount)
    else:
        due = flt(doc.grand_total) - flt(doc.advance_paid)
    if due <= 0:
        frappe.throw("Nothing is due on this document.")

    # reuse an open Payment Request (e.g. one accounts already created)
    existing = frappe.db.get_value("Payment Request", {
        "reference_doctype": dt,
        "reference_name": dn,
        "docstatus": 1,
        "status": ["in", ["Requested", "Initiated"]],
    }, "name")

    if existing:
        pr = frappe.get_doc("Payment Request", existing)
    else:
        gateway_account = frappe.db.get_value("Payment Gateway Account", {
            "payment_gateway": ["like", "Razorpay%"],
            "currency": doc.currency,
        }, "name")
        if not gateway_account:
            frappe.throw("Online payment is not configured.")

        from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

        portal_user = frappe.session.user
        try:
            frappe.set_user("Administrator")  # ownership already verified above
            pr = make_payment_request(
                dt=dt, dn=dn,
                recipient_id=portal_user,
                payment_gateway_account=gateway_account,
                mute_email=1, submit_doc=1, return_doc=1,
            )
        finally:
            frappe.set_user(portal_user)

    return pr.get_payment_url()

def _create_or_get_journal_entry_payment_url(dn, customer):
    """Razorpay URL for an open receivable Journal Entry (e.g. opening balance / debit-note JE).
    ERPNext's make_payment_request() does not support Journal Entry, so the Payment Request is built here.
    The amount is the live Payment Ledger balance of that JE for this customer, never a client value."""
    from customer_portal.www.get_base_context import get_open_journal_entries

    row = next((r for r in get_open_journal_entries(customer) if r.name == dn), None)
    if not row:
        frappe.throw("Nothing is due on this document.")
    due = flt(row.outstanding_amount)

    company = frappe.db.get_value("Journal Entry", dn, "company")
    currency = frappe.get_cached_value("Company", company, "default_currency")

    existing = frappe.db.get_value("Payment Request", {
        "reference_doctype": "Journal Entry",
        "reference_name": dn,
        "party": customer,
        "docstatus": 1,
        "status": ["in", ["Requested", "Initiated"]],
    }, "name")
    if existing:
        pr = frappe.get_doc("Payment Request", existing)
        if flt(pr.grand_amount) == due:
            return pr.get_payment_url()
        # balance changed since the link was made: cancel the stale request and issue a fresh one
        frappe.db.set_value("Payment Request", existing, "status", "Cancelled")

    gateway_account = frappe.db.get_value("Payment Gateway Account", {
        "payment_gateway": ["like", "Razorpay%"],
        "currency": currency,
    }, "name")
    if not gateway_account:
        frappe.throw("Online payment is not configured.")
    ga = frappe.db.get_value("Payment Gateway Account", gateway_account,
        ["payment_gateway", "payment_account", "payment_channel", "message"], as_dict=True)

    portal_user = frappe.session.user
    try:
        frappe.set_user("Administrator")  # ownership verified above via the customer's own ledger
        pr = frappe.new_doc("Payment Request")
        pr.update({
            "payment_gateway_account": gateway_account,
            "payment_gateway": ga.payment_gateway,
            "payment_account": ga.payment_account,
            "payment_channel": ga.payment_channel,
            "payment_request_type": "Inward",
            "company": company,
            "party_type": "Customer",
            "party": customer,
            "reference_doctype": "Journal Entry",
            "reference_name": dn,
            "grand_amount": due,
            "currency": currency,
            "email_to": portal_user,
            "subject": f"Payment Request for {dn}",
            "message": ga.message or f"Payment for {dn}",
            "mute_email": 1,
        })
        pr.flags.mute_email = True
        pr.insert(ignore_permissions=True)
        pr.submit()
    finally:
        frappe.set_user(portal_user)

    return pr.get_payment_url()