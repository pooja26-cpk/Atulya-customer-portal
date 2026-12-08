import frappe
from frappe.utils import flt, formatdate, getdate, nowdate
from .get_base_context import get_base_context, get_open_journal_entries

def get_context(context):
    context = get_base_context(context)
    context.title = "Payments"

    order_param = frappe.form_dict.get("order")
    invoice_param = frappe.form_dict.get("invoice")
    
    today = getdate(nowdate())
    total_outstanding = 0
    invoices = []
    
    if order_param:
        context.payment_type = "Order Advance"
        so = frappe.get_doc("Sales Order", order_param)
        if so.customer != context.customer_id:
            frappe.throw("Not Authorized", frappe.PermissionError)
            
        advance_paid = flt(so.advance_paid)
        outstanding = flt(so.grand_total) - advance_paid
        
        invoices.append(frappe._dict({
            "dt": "Sales Order",
            "name": so.name,
            "due_date": so.delivery_date,
            "formatted_due_date": formatdate(so.delivery_date, "dd MMM yyyy") if so.delivery_date else "—",
            "outstanding_amount": outstanding,
            "outstanding_formatted": frappe.utils.fmt_money(outstanding, precision=0),
            "display_status": "Advance Required",
            "status_color": "var(--primary)"
        }))
        total_outstanding = outstanding
    else:
        context.payment_type = "Invoice Payment"
        filters = {"customer": context.customer_id, "docstatus": 1, "status": ["in", ["Unpaid", "Overdue", "Partly Paid"]]}
        
        if invoice_param:
            filters["name"] = invoice_param
            
        # Calculate totals across ALL unpaid invoices
        inv_list = frappe.get_all(
            "Sales Invoice",
            filters=filters,
            fields=["name", "posting_date", "due_date", "grand_total", "outstanding_amount", "status", "currency"],
            order_by="due_date asc"
        )
        
        for i in inv_list:
            i.dt = "Sales Invoice"

        # Open Journal Entries (debit-type JEs against the customer) have no Sales Invoice
        if not invoice_param:
            for je in get_open_journal_entries(context.customer_id):
                je.dt = "Journal Entry"
                je.status = "Unpaid"
                inv_list.append(je)
            inv_list.sort(key=lambda r: (r.due_date or r.posting_date or getdate(nowdate())))

        total_outstanding = sum(flt(i.outstanding_amount) for i in inv_list)
        context.total_invoices_count = len(inv_list)
        
        for inv in inv_list:
            inv.formatted_due_date = formatdate(inv.due_date, "dd MMM yyyy") if inv.due_date else "—"
            inv.is_overdue = inv.due_date and getdate(inv.due_date) < today
            inv.outstanding_formatted = frappe.utils.fmt_money(inv.outstanding_amount, precision=0)
            
            # Format the status label for display
            if inv.is_overdue:
                inv.display_status = "Overdue"
                inv.status_color = "var(--danger)"
            elif inv.status == "Partly Paid":
                inv.display_status = f"Partial — ₹{inv.outstanding_formatted} remaining"
                inv.status_color = "var(--neutral-400)"
            else:
                inv.display_status = f"Due {formatdate(inv.due_date, 'dd MMM')}"
                inv.status_color = "var(--neutral-400)"
                
            invoices.append(inv)
            
    context.unpaid_invoices = invoices
    context.total_outstanding = frappe.utils.fmt_money(total_outstanding, precision=0)
    if context.payment_type == "Order Advance":
        context.total_invoices_count = 1
        
    company = None
    if invoices and context.payment_type == "Invoice Payment":
        company = frappe.db.get_value(invoices[0].dt, invoices[0].name, "company")
    elif context.payment_type == "Order Advance" and order_param:
        company = frappe.db.get_value("Sales Order", order_param, "company")
    else:
        invoice_docs = frappe.get_all(
            "Sales Invoice",
            filters={"customer": context.customer_id, "docstatus": 1, "outstanding_amount": [">", 0]},
            limit=1,
            fields=["company"]
        )
        company = invoice_docs[0].company if invoice_docs else None

    context.company = company

    if company:
        bank_accts = frappe.get_all(
            "Bank Account",
            filters={"company": company, "is_company_account": 1},
            fields=["name", "account_name", "account", "bank", "bank_account_no", "branch_code"]
        )
        for ba in bank_accts:
            bank_doc = frappe.get_doc("Bank", ba.bank) if ba.bank else None
            ba.bank_name = bank_doc.bank_name if bank_doc else ""
            ba.ifsc_code = ba.get("ifsc_code") or getattr(bank_doc, "ifsc_code", "") or getattr(bank_doc, "swift_number", "") or ""
            ba.branch_code = ba.branch_code or ""

        context.bank_accounts = bank_accts
        context.company_currency = frappe.get_value("Company", company, "default_currency") or "INR"

    
    # Also fetch recent Payment Entries for Payment History
    page_size = 5
    try:
        history_page = max(1, int(frappe.form_dict.get("history_page", 1)))
    except (ValueError, TypeError):
        history_page = 1

    payment_filters = {"party_type": "Customer", "party": context.customer_id, "docstatus": 1}
    total_history_count = frappe.db.count("Payment Entry", filters=payment_filters)
    total_history_pages = max(1, (total_history_count + page_size - 1) // page_size)
    if history_page > total_history_pages:
        history_page = total_history_pages

    start = (history_page - 1) * page_size
    payment_entries = frappe.get_all(
        "Payment Entry",
        filters=payment_filters,
        fields=["name", "posting_date", "reference_no", "paid_amount", "status"],
        order_by="posting_date desc",
        limit_start=start,
        limit_page_length=page_size,
    )

    for pe in payment_entries:
        pe.formatted_date = formatdate(pe.posting_date, "dd MMM yy")
        pe.amount_formatted = frappe.utils.fmt_money(pe.paid_amount, precision=0)
        pe.ref_label = pe.reference_no if pe.reference_no else pe.name
        pe.status_label = "Cleared" if pe.status == "Submitted" else pe.status

    context.total_history_count = total_history_count
    context.history_page = history_page
    context.total_history_pages = total_history_pages
    context.history_start = start + 1 if payment_entries else 0
    context.history_end = start + len(payment_entries)
    context.payment_history = payment_entries

    return context