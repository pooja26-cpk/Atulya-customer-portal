import frappe
from frappe.utils import flt

ALLOWED = ("Sales Invoice", "Sales Order")


def create_or_get_payment_url(dt, dn, customer):
    """Return a Razorpay checkout URL for a customer's own invoice/order.
    Reuses an open Payment Request if one already exists."""
    if dt not in ALLOWED or not dn:
        frappe.throw("Invalid request.")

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