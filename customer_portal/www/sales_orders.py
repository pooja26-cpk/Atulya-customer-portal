import frappe
from frappe.utils import formatdate
from .get_base_context import get_base_context

def get_context(context):
    context = get_base_context(context)
    context.title = "Sales Orders"

    # Filters
    search_q = frappe.form_dict.get("search", "")
    status_filter = frappe.form_dict.get("status", "")
    time_filter = frappe.form_dict.get("time", "")
    date_filter = frappe.form_dict.get("date", "")
    
    page_size = 10
    try:
        page = max(1, int(frappe.form_dict.get("page", 1)))
    except (ValueError, TypeError):
        page = 1

    filters = {"customer": context.customer_id, "docstatus": ("!=", 2)}
    if status_filter and status_filter != "All Statuses":
        filters["status"] = status_filter

    from frappe.utils import add_months, get_first_day, get_last_day, today
    if date_filter:
        filters["transaction_date"] = date_filter
    elif time_filter:
        if time_filter == "this_month":
            filters["transaction_date"] = ["between", [get_first_day(today()), get_last_day(today())]]
        elif time_filter == "last_3_months":
            filters["transaction_date"] = ["between", [get_first_day(add_months(today(), -3)), get_last_day(today())]]
        elif time_filter == "this_year":
            from datetime import datetime
            current_year = datetime.now().year
            filters["transaction_date"] = ["between", [f"{current_year}-01-01", f"{current_year}-12-31"]]

    # Fetch Sales Orders
    if search_q:
        or_filters = [
            ["name", "like", f"%{search_q}%"],
            ["po_no", "like", f"%{search_q}%"]
        ]
        total_count = len(frappe.get_all("Sales Order", filters=filters, or_filters=or_filters, pluck="name", ignore_permissions=True))
    else:
        or_filters = None
        total_count = frappe.db.count("Sales Order", filters=filters)

    total_pages = max(1, (total_count + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size

    orders = frappe.get_all(
        "Sales Order",
        filters=filters,
        or_filters=or_filters,
        fields=["name", "transaction_date", "status", "grand_total", "currency", "docstatus", "workflow_state"],
        order_by="transaction_date desc, name desc",
        limit_start=start,
        limit_page_length=page_size,
        ignore_permissions=True
    )

    context.total_count = total_count
    context.page = page
    context.total_pages = total_pages
    context.page_start = start + 1 if orders else 0
    context.page_end = start + len(orders)

    order_names = [o.name for o in orders]
    items_count_map = {}
    invoice_map = {}
    delivery_map = {}
    if order_names:
        from collections import Counter
        items_count_map = Counter(
            frappe.get_all(
                "Sales Order Item",
                filters={"parent": ["in", order_names]},
                pluck="parent",
                ignore_permissions=True,
            )
        )

        for row in frappe.get_all(
            "Sales Invoice Item",
            filters={"sales_order": ["in", order_names]},
            fields=["sales_order", "parent"],
            ignore_permissions=True,
        ):
            invoice_map.setdefault(row.sales_order, row.parent)

        for row in frappe.get_all(
            "Delivery Note Item",
            filters={"against_sales_order": ["in", order_names]},
            fields=["against_sales_order", "parent"],
            ignore_permissions=True,
        ):
            delivery_map.setdefault(row.against_sales_order, row.parent)

    for order in orders:
        order.formatted_date = formatdate(order.transaction_date, "dd MMM yyyy")
        
        if order.docstatus == 0:
            if order.get("workflow_state") == "Draft":
                order.status = "Draft"
            else:
                order.status = "Pending Approval"
        
        order.items_count = items_count_map.get(order.name, 0)
        order.invoice_name = invoice_map.get(order.name) or "—"
        order.delivery_name = delivery_map.get(order.name) or "—"

    context.orders = orders
    return context