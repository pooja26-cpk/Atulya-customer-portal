import frappe
from frappe.utils import formatdate, getdate, nowdate
from .get_base_context import get_base_context

def get_context(context):
    context = get_base_context(context)
    context.title = "Invoices"

    # Filters
    search_q = frappe.form_dict.get("search", "")
    status_filter = frappe.form_dict.get("status", "")
    time_filter = frappe.form_dict.get("time", "all_time")
    
    page_size = 10
    try:
        page = max(1, int(frappe.form_dict.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    
    filters = {"customer": context.customer_id, "docstatus": 1}
    
    if status_filter and status_filter != "All Statuses":
        filters["status"] = status_filter
        
    date_filter = frappe.form_dict.get("date", "")
    
    if date_filter:
        filters["posting_date"] = date_filter
    elif time_filter and time_filter != "all_time":
        from frappe.utils import add_months, get_first_day, get_last_day, today
        if time_filter == "this_month":
            filters["posting_date"] = ["between", [get_first_day(today()), get_last_day(today())]]
        elif time_filter == "last_3_months":
            filters["posting_date"] = ["between", [get_first_day(add_months(today(), -3)), get_last_day(today())]]
        elif time_filter == "this_year":
            from datetime import datetime
            current_year = datetime.now().year
            filters["posting_date"] = ["between", [f"{current_year}-01-01", f"{current_year}-12-31"]]

    if search_q:
        or_filters = [
            ["name", "like", f"%{search_q}%"],
            ["po_no", "like", f"%{search_q}%"]
        ]
        total_count = len(frappe.get_all("Sales Invoice", filters=filters, or_filters=or_filters, pluck="name"))
    else:
        or_filters = None
        total_count = frappe.db.count("Sales Invoice", filters=filters)

    total_pages = max(1, (total_count + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size

    invoices = frappe.get_all(
        "Sales Invoice",
        filters=filters,
        or_filters=or_filters,
        fields=["name", "posting_date", "due_date", "grand_total", "outstanding_amount", "status", "currency", "po_no", "is_return"],
        order_by="posting_date desc",
        limit_start=start,
        limit_page_length=page_size
    )

    context.total_count = total_count
    context.page = page
    context.total_pages = total_pages
    context.page_start = start + 1 if invoices else 0
    context.page_end = start + len(invoices)

    today = getdate(nowdate())

    # KPI calculations via aggregate queries instead of fetching all rows
    kpi_rows = frappe.get_all(
        "Sales Invoice",
        filters=filters,
        fields=[
            {"SUM": "grand_total", "as": "total_billed"},
            {"SUM": "outstanding_amount", "as": "total_outstanding"},
        ],
    )
    kpi_row = kpi_rows[0] if kpi_rows else frappe._dict()
    total_billed = kpi_row.get("total_billed") or 0
    outstanding = kpi_row.get("total_outstanding") or 0
    total_paid = total_billed - outstanding
    outstanding_count = frappe.db.count("Sales Invoice", filters={**filters, "outstanding_amount": [">", 0]})
    overdue_rows = frappe.get_all(
        "Sales Invoice",
        filters={**filters, "outstanding_amount": [">", 0], "due_date": ["<", nowdate()]},
        fields=[{"SUM": "outstanding_amount", "as": "overdue"}],
    )
    overdue = (overdue_rows[0].get("overdue") if overdue_rows else 0) or 0
                
    inv_names_needing_so = [inv.name for inv in invoices if not inv.po_no]
    so_map = {}
    if inv_names_needing_so:
        si_items = frappe.get_all(
            "Sales Invoice Item",
            filters={"parent": ["in", inv_names_needing_so], "sales_order": ["is", "set"]},
            fields=["parent", "sales_order"],
        )
        for row in si_items:
            so_map.setdefault(row.parent, row.sales_order)

    for inv in invoices:
        # Formatting for UI
        paid_amt = inv.grand_total - inv.outstanding_amount
        if inv.is_return:
            paid_amt = 0
            
        inv.formatted_date = formatdate(inv.posting_date, "dd MMM yyyy")
        inv.formatted_due_date = formatdate(inv.due_date, "dd MMM yyyy") if inv.due_date else "—"
        inv.is_overdue = inv.due_date and getdate(inv.due_date) < today and inv.outstanding_amount > 0 and not inv.is_return
        inv.paid_amount = paid_amt
        
        # order ref
        inv.order_ref = inv.po_no or so_map.get(inv.name) or "—"
            
    def format_kpi(amount):
        if amount >= 100000:
            return f"₹{amount/100000:.1f}L"
        return frappe.utils.fmt_money(amount)
        
    context.kpi = {
        "total_billed": format_kpi(total_billed),
        "total_paid": format_kpi(total_paid),
        "outstanding": format_kpi(outstanding),
        "outstanding_count": outstanding_count,
        "overdue": format_kpi(overdue) if overdue >= 100000 else frappe.utils.fmt_money(overdue, precision=0)
    }
    
    context.invoices = invoices
    return context
