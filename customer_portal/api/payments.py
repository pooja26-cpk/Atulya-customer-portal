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
    The controller swallows exceptions, so every failure is logged in full under 'Portal: JE payment'."""
    # Frappe passes (doc, method, *args); tolerate versions that pass (doc, status)
    status = status or (args[0] if args else None)
    if status is None and method in ("Authorized", "Completed", "Verified"):
        status = method
    if status not in ("Authorized", "Completed", "Verified"):
        return

    data = frappe.flags.get("data") or {}
    payment_id = data.get("razorpay_payment_id")
    try:
        if not payment_id:
            raise frappe.ValidationError(f"No razorpay_payment_id in gateway data for {doc.name}: {data}")
        create_payment_entry_for_journal_entry(doc.name, payment_id)
    except Exception:
        frappe.log_error(title="Portal: JE payment", message=frappe.get_traceback())


def create_payment_entry_for_journal_entry(je_name, payment_id):
    """Create + submit a Payment Entry against a Journal Entry for a Razorpay payment.
    Runs as Administrator: the paying portal user has no Payment Entry permission, and ERPNext's
    own Payment Request flow does the same. The amount is what Razorpay actually took.
    Returns the Payment Entry name (idempotent per payment_id)."""
    previous_user = frappe.session.user
    try:
        frappe.set_user("Administrator")
        return _create_payment_entry_for_journal_entry(je_name, payment_id)
    finally:
        frappe.set_user(previous_user)


def _create_payment_entry_for_journal_entry(je_name, payment_id):
    import requests
    from payments.utils import get_payment_gateway_controller

    existing = frappe.db.get_value("Payment Entry", {"reference_no": payment_id, "docstatus": ["<", 2]}, "name")
    if existing:
        return existing

    doc = frappe.get_doc("Journal Entry", je_name)
    currency = frappe.get_cached_value("Company", doc.company, "default_currency")
    gateway_account = frappe.db.get_value("Payment Gateway Account", {
        "payment_gateway": ["like", "Razorpay%"], "currency": currency,
    }, ["payment_gateway", "payment_account"], as_dict=True)
    if not gateway_account or not gateway_account.payment_account:
        frappe.throw(f"Payment Gateway Account for Razorpay ({currency}) has no Payment Account (bank/clearing account).")

    settings = get_payment_gateway_controller(gateway_account.payment_gateway)
    resp = requests.get(
        f"https://api.razorpay.com/v1/payments/{payment_id}",
        auth=(settings.api_key, settings.get_password("api_secret", raise_exception=False)),
        timeout=20,
    ).json()
    if resp.get("status") not in ("authorized", "captured"):
        frappe.throw(f"Unexpected Razorpay status for {payment_id}: {resp}")
    paid = flt(resp.get("amount")) / 100.0

    jea = next((a for a in doc.accounts if a.party_type == "Customer" and flt(a.debit) > 0), None)
    if not jea:
        frappe.throw(f"{je_name} has no customer debit row to settle.")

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
    pe.remarks = f"Online payment via Razorpay ({payment_id}) against {je_name}"
    pe.append("references", {
        "reference_doctype": "Journal Entry",
        "reference_name": je_name,
        "allocated_amount": paid,
    })
    # Carry over the Journal Entry's cost center and accounting dimensions (e.g. Brand, which this
    # company requires on the receivable account); without them GL/Payment Ledger posting is rejected.
    from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

    if jea.get("cost_center"):
        pe.cost_center = jea.cost_center
    for dim in get_accounting_dimensions():
        value = jea.get(dim) or doc.get(dim)
        if value:
            pe.set(dim, value)

    pe.setup_party_account_field()
    pe.set_missing_values()
    pe.set_missing_ref_details()
    pe.flags.ignore_permissions = True
    pe.insert(ignore_permissions=True)
    pe.submit()
    return pe.name


def reconcile_journal_entry_payments():
    """Create Payment Entries for Razorpay payments against Journal Entries that have none.
    Run:  bench --site <site> execute customer_portal.api.payments.reconcile_journal_entry_payments
    Errors are printed, not swallowed, so they show what is blocking the Payment Entry."""
    import json

    rows = frappe.get_all("Integration Request", filters={
        "reference_doctype": "Journal Entry",
        "status": ["in", ["Authorized", "Completed"]],
    }, fields=["name", "reference_docname", "data"], order_by="creation asc")

    frappe.flags.ignore_account_permission = True
    for r in rows:
        payment_id = (json.loads(r.data or "{}")).get("razorpay_payment_id")
        if not payment_id:
            print(f"{r.name}: no razorpay_payment_id in data, skipped")
            continue
        if frappe.db.exists("Payment Entry", {"reference_no": payment_id, "docstatus": ["<", 2]}):
            print(f"{r.reference_docname} / {payment_id}: Payment Entry already exists, skipped")
            continue
        from customer_portal.www.get_base_context import get_open_journal_entries
        party = frappe.db.get_value("Journal Entry Account",
            {"parent": r.reference_docname, "party_type": "Customer"}, "party")
        if r.reference_docname not in [j.name for j in get_open_journal_entries(party)]:
            print(f"{r.reference_docname} / {payment_id}: Journal Entry is already settled, so this is an "
                  f"extra payment. Refund it in Razorpay or book it as a customer advance. Skipped.")
            continue
        pe = create_payment_entry_for_journal_entry(r.reference_docname, payment_id)
        print(f"{r.reference_docname} / {payment_id} -> {pe}")
    frappe.db.commit()


def debug_customer_outstanding(customer):
    """Print what makes up the dashboard 'Total Outstanding' for a customer.
    Run:  bench --site <site> execute customer_portal.api.payments.debug_customer_outstanding --kwargs "{'customer': 'ATDL00007'}"
    (use the customer's ERPNext name; see Customer list)"""
    company = frappe.db.get_single_value("Global Defaults", "default_company")
    print("Company used by dashboard:", company)

    print("\n-- GL Entries for the customer (what get_customer_outstanding sums) --")
    gl = frappe.get_all("GL Entry", filters={"party_type": "Customer", "party": customer, "is_cancelled": 0},
        fields=["company", "posting_date", "voucher_type", "voucher_no", "account", "debit", "credit"],
        order_by="posting_date asc, creation asc")
    for g in gl:
        print(f"{g.company} | {g.posting_date} | {g.voucher_type} {g.voucher_no} | {g.account} | Dr {g.debit} Cr {g.credit}")
    print("GL net (Dr - Cr):", sum(g.debit - g.credit for g in gl), "| in dashboard company:",
          sum(g.debit - g.credit for g in gl if g.company == company))

    print("\n-- Open Sales Orders (unbilled) --")
    for so in frappe.get_all("Sales Order", filters={"customer": customer, "docstatus": 1,
            "status": ["not in", ["Closed", "Completed", "Cancelled"]]},
            fields=["name", "company", "grand_total", "per_billed", "advance_paid", "status"]):
        print(so)

    print("\n-- Open Payment Ledger items --")
    for r in frappe.db.sql("""select against_voucher_type, against_voucher_no, sum(amount) as outstanding
        from `tabPayment Ledger Entry` where party_type='Customer' and party=%s and delinked=0
        group by against_voucher_type, against_voucher_no having abs(sum(amount)) > 0.005""", customer, as_dict=True):
        print(r)

    print("\n-- Payment Entries --")
    for pe in frappe.get_all("Payment Entry", filters={"party_type": "Customer", "party": customer},
            fields=["name", "docstatus", "company", "posting_date", "paid_amount", "unallocated_amount", "reference_no"]):
        print(pe)