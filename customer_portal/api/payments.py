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
    """Razorpay checkout URL for an open receivable Journal Entry.

    ERPNext v16 does not allow Payment Requests against a Journal Entry, so this talks to the
    Razorpay gateway controller directly. The amount is the live Payment Ledger balance of the JE
    for this customer. When Razorpay confirms, the gateway calls run_method("on_payment_authorized")
    on the Journal Entry, which is hooked to journal_entry_on_payment_authorized() below."""
    from customer_portal.www.get_base_context import get_open_journal_entries
    from payments.utils import get_payment_gateway_controller

    row = next((r for r in get_open_journal_entries(customer) if r.name == dn), None)
    if not row:
        frappe.throw("Nothing is due on this document.")
    due = flt(row.outstanding_amount)

    je = frappe.db.get_value("Journal Entry", dn, ["company"], as_dict=True)
    currency = frappe.get_cached_value("Company", je.company, "default_currency")

    gateway_account = frappe.db.get_value("Payment Gateway Account", {
        "payment_gateway": ["like", "Razorpay%"],
        "currency": currency,
    }, ["name", "payment_gateway", "payment_account"], as_dict=True)
    if not gateway_account:
        frappe.throw("Online payment is not configured.")

    controller = get_payment_gateway_controller(gateway_account.payment_gateway)
    controller.validate_transaction_currency(currency)

    return controller.get_payment_url(
        amount=due,
        title=je.company,
        description=f"Payment for {dn}",
        reference_doctype="Journal Entry",
        reference_docname=dn,
        payer_email=frappe.session.user,
        payer_name=frappe.db.get_value("Customer", customer, "customer_name"),
        order_id=dn,
        currency=currency,
        payment_gateway=gateway_account.payment_gateway,
    )


def journal_entry_on_payment_authorized(doc, method=None, status=None, *args, **kwargs):
    """doc_events hook for Journal Entry.on_payment_authorized (called by the Razorpay controller).
    Creates and submits a Payment Entry against the Journal Entry for the amount Razorpay actually took."""
    # Frappe passes (doc, method, *args); tolerate versions that pass (doc, status)
    status = status or (args[0] if args else None)
    if status is None and method in ("Authorized", "Completed", "Verified"):
        status = method
    if status not in ("Authorized", "Completed", "Verified"):
        return

    data = frappe.flags.get("data") or {}
    payment_id = data.get("razorpay_payment_id")
    if not payment_id:
        frappe.log_error(f"No razorpay_payment_id for {doc.name}: {data}", "Portal: JE payment")
        return

    # idempotent: gateway can call back twice
    if frappe.db.exists("Payment Entry", {"reference_no": payment_id, "docstatus": ["<", 2]}):
        return

    from payments.utils import get_payment_gateway_controller
    import requests

    gateway_account = frappe.db.get_value("Payment Gateway Account", {
        "payment_gateway": ["like", "Razorpay%"],
        "currency": frappe.get_cached_value("Company", doc.company, "default_currency"),
    }, ["payment_gateway", "payment_account"], as_dict=True)
    settings = get_payment_gateway_controller(gateway_account.payment_gateway)

    resp = requests.get(
        f"https://api.razorpay.com/v1/payments/{payment_id}",
        auth=(settings.api_key, settings.get_password("api_secret", raise_exception=False)),
        timeout=20,
    ).json()
    if resp.get("status") not in ("authorized", "captured"):
        frappe.log_error(f"Unexpected Razorpay status for {payment_id}: {resp}", "Portal: JE payment")
        return
    paid = flt(resp.get("amount")) / 100.0

    # the receivable row of this Journal Entry (debit with a customer party)
    jea = next((a for a in doc.accounts if a.party_type == "Customer" and flt(a.debit) > 0), None)
    if not jea:
        frappe.log_error(f"No customer debit row on {doc.name}", "Portal: JE payment")
        return

    from erpnext.accounts.party import get_party_account  # noqa: F401  (kept for clarity)

    pe = frappe.new_doc("Payment Entry")
    pe.payment_type = "Receive"
    pe.company = doc.company
    pe.posting_date = frappe.utils.nowdate()
    pe.party_type = "Customer"
    pe.party = jea.party
    pe.paid_from = jea.account
    pe.paid_to = gateway_account.payment_account
    pe.paid_amount = paid
    pe.received_amount = paid
    pe.reference_no = payment_id
    pe.reference_date = frappe.utils.nowdate()
    pe.remarks = f"Online payment via Razorpay ({payment_id}) against {doc.name}"
    pe.append("references", {
        "reference_doctype": "Journal Entry",
        "reference_name": doc.name,
        "allocated_amount": paid,
    })
    pe.setup_party_account_field()
    pe.set_missing_values()
    pe.flags.ignore_permissions = True
    pe.insert(ignore_permissions=True)
    pe.submit()