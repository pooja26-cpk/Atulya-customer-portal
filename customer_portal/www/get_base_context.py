import frappe
from frappe.utils import nowdate, flt


def get_open_journal_entries(customer):
    """Open receivable Journal Entries (e.g. opening-balance / debit-note JEs) for a customer.
    These have no Sales Invoice, so they never appear in Sales Invoice outstanding.
    Uses the Payment Ledger so partly-settled JEs and unreferenced credit notes net out correctly."""
    return frappe.db.sql("""
        SELECT against_voucher_no AS name,
               MIN(posting_date)  AS posting_date,
               MIN(due_date)      AS due_date,
               SUM(amount)        AS outstanding_amount
        FROM `tabPayment Ledger Entry`
        WHERE party_type = 'Customer' AND party = %s
          AND delinked = 0
          AND against_voucher_type = 'Journal Entry'
        GROUP BY against_voucher_no
        HAVING SUM(amount) > 0.005
        ORDER BY MIN(posting_date)
    """, (customer,), as_dict=True)

def get_base_context(context):
    user = frappe.session.user
    if user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/portal"
        raise frappe.Redirect

    context.no_cache = 1
    context.title = "Customer Portal - Atulya Electrical"
    
    user_doc = frappe.get_doc("User", user)
    context.user_name = user_doc.full_name
    context.customer_id = "Not Linked"

    # 1. Fetch Contact & Customer
    contact = frappe.db.get_value("Contact", {"email_id": user}, ["name", "first_name", "last_name"], as_dict=True)
    cust = None
    if contact:
        cust = frappe.db.get_value("Dynamic Link", 
            {"parent": contact.name, "parenttype": "Contact", "link_doctype": "Customer"}, 
            "link_name"
        )
    
    if not cust:
        cust = frappe.db.get_value("Portal User", {"user": user, "parenttype": "Customer"}, "parent")
        
    if not cust:
        context.error = "No customer linked to this account."
        return context
        
    import re
    # Fetch Customer Document
    customer_doc = frappe.get_doc("Customer", cust)
    context.customer_id = cust
    context.display_customer_id = re.sub(r"CUST-\d{4}-", "CUST-", cust) if cust else cust
    context.customer_name = customer_doc.customer_name
    if user_doc.last_login:
        context.last_login = "Today, " + frappe.utils.format_datetime(user_doc.last_login, "h:mm a")
    else:
        context.last_login = ""
        
    context.is_account_locked = customer_doc.get("is_account_locked")
    context.lock_reason = customer_doc.get("lock_reason")

    path = (frappe.request.path or "").rstrip("/") if frappe.request else ""
    is_dashboard = path in ("", "/portal", "/dashboard")
    is_new_order = path in ("/new-order", "/new_order")

    # Unread Notifications Count (used in sidebar & topbar on all pages)
    context.notification_count = frappe.db.count("Notification Log", filters={
        "for_user": user,
        "read": 0,
        "type": ["not in", ["Email"]]
    })

    # Overdue count (used in sidebar badge on all pages)
    context.overdue_count = frappe.db.count("Sales Invoice", filters={
        "customer": cust, "docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<", nowdate()]
    })

    if is_new_order:
        context.available_items = frappe.get_all("Item",
            filters={"disabled": 0, "is_sales_item": 1},
            fields=["item_code", "item_name"])
    else:
        context.available_items = []

    if not is_dashboard:
        return context

    # 2. Fetch Dashboard KPIs & Lists (only on /portal / /dashboard)
    inv = frappe.db.sql("""
        SELECT
            SUM(outstanding_amount)                                  AS total_outstanding,
            SUM(CASE WHEN due_date < %s THEN outstanding_amount ELSE 0 END) AS overdue_amount,
            COUNT(*)                                                 AS inv_count,
            SUM(CASE WHEN due_date < %s THEN 1 ELSE 0 END)           AS overdue_count
        FROM `tabSales Invoice`
        WHERE customer = %s AND docstatus = 1 AND outstanding_amount > 0
    """, (nowdate(), nowdate(), cust), as_dict=True)[0]
    company = frappe.db.get_single_value("Global Defaults", "default_company")
    
    limit_info = frappe.db.get_value("Customer Credit Limit", {"parent": cust, "company": company}, ["credit_limit", "bypass_credit_limit_check"], as_dict=True) or {}
    
    credit_limit = flt(limit_info.get("credit_limit"))
    ignore_so = limit_info.get("bypass_credit_limit_check", 0)
    
    try:
        from erpnext.selling.doctype.customer.customer import get_customer_outstanding
        outstanding = get_customer_outstanding(cust, company, ignore_outstanding_sales_order=ignore_so)
    except ImportError:
        outstanding = flt(inv.total_outstanding)
        
    avail_credit = max(credit_limit - outstanding, 0)
    util_pct = (outstanding / credit_limit * 100) if credit_limit else 0
    
    sales = frappe.db.sql("""
        SELECT SUM(base_grand_total)
        FROM `tabSales Order`
        WHERE customer = %s AND docstatus = 1
          AND MONTH(transaction_date) = MONTH(CURDATE())
          AND YEAR(transaction_date)  = YEAR(CURDATE())
    """, cust)[0][0] or 0
    
    # Fetch sales target from a custom field on Customer, fallback to 500000 if not set
    sales_target = flt(frappe.db.get_value("Customer", cust, "dealer_monthly_target"))
    achievement_pct = min((sales / sales_target * 100) if sales_target else 0, 100)
    
    context.total_outstanding = outstanding
    context.invoice_outstanding = flt(inv.total_outstanding)
    je_outstanding = sum(flt(j.outstanding_amount) for j in get_open_journal_entries(cust))
    context.journal_outstanding = je_outstanding
    context.unbilled_orders_amount = max(0, outstanding - flt(inv.total_outstanding) - je_outstanding)
    context.overdue_amount = flt(inv.overdue_amount)
    
    # Fetch specific overdue invoices for the alert banner
    overdue_invoices = frappe.get_all("Sales Invoice",
        filters={"customer": cust, "docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<", nowdate()]},
        fields=["name", "outstanding_amount", "due_date"],
        order_by="due_date asc", limit=3
    )
    context.overdue_invoices = overdue_invoices

    context.credit_limit = credit_limit
    context.available_credit = avail_credit
    context.utilisation_pct = round(util_pct, 2)
    context.current_sales = flt(sales)
    context.sales_target = sales_target
    context.achievement_pct = round(achievement_pct, 2)
    context.inv_count = inv.inv_count or 0
    context.overdue_count = inv.overdue_count or 0
    
    # Fetch "Bills crossing credit days" (invoices past their due date)
    credit_days_date = nowdate()
    context.bills_crossing_credit_days = frappe.db.count("Sales Invoice", filters={
        "customer": cust, "docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<", credit_days_date]
    })
    
    crossing_invoices = frappe.get_all("Sales Invoice", 
        filters={"customer": cust, "docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<", credit_days_date]}, 
        order_by="due_date asc", limit=3, fields=["name"]
    )
    context.crossing_invoices = [inv.name for inv in crossing_invoices]
    
    oldest = frappe.get_all("Sales Invoice", filters={"customer": cust, "docstatus": 1, "outstanding_amount": [">", 0]}, order_by="posting_date asc", limit=1, fields=["name", "posting_date"])
    context.oldest_bill = f"{oldest[0].name} ({frappe.utils.date_diff(nowdate(), oldest[0].posting_date)} days)" if oldest else "-"
    
    # Pending Invoices
    context.pending_invoices = frappe.get_all("Sales Invoice", 
        filters={"customer": cust, "docstatus": 1, "outstanding_amount": [">", 0]},
        fields=["name", "po_no", "posting_date", "due_date", "grand_total", "outstanding_amount", "status"],
        order_by="posting_date desc", limit=5)
        
    # Recent Orders
    context.recent_orders = frappe.get_all("Sales Order", 
        filters={"customer": cust, "docstatus": 1},
        fields=["name", "transaction_date", "total_qty", "grand_total", "status"],
        order_by="transaction_date desc, name desc", limit=5, ignore_permissions=True)

    return context