import frappe
from frappe.utils import formatdate
from .get_base_context import get_base_context

def get_context(context):
    context = get_base_context(context)
    context.title = "Delivery Notes"
    
    # Filters
    search_q = frappe.form_dict.get("search", "")
    status_filter = frappe.form_dict.get("status", "")
    time_filter = frappe.form_dict.get("time", "all_time")
    date_filter = frappe.form_dict.get("date", "")
    
    page_size = 10
    try:
        page = max(1, int(frappe.form_dict.get("page", 1)))
    except (ValueError, TypeError):
        page = 1

    filters = {"customer": context.customer_id, "docstatus": 1}
    
    if status_filter and status_filter != "All Statuses":
        filters["status"] = status_filter
        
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
            ["lr_no", "like", f"%{search_q}%"]
        ]
        total_count = len(frappe.get_all("Delivery Note", filters=filters, or_filters=or_filters, pluck="name"))
    else:
        or_filters = None
        total_count = frappe.db.count("Delivery Note", filters=filters)

    total_pages = max(1, (total_count + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size

    delivery_notes = frappe.get_all(
        "Delivery Note",
        filters=filters,
        or_filters=or_filters,
        fields=["name", "posting_date", "transporter", "lr_no", "status", "lr_date"],
        order_by="posting_date desc",
        limit_start=start,
        limit_page_length=page_size
    )

    context.total_count = total_count
    context.page = page
    context.total_pages = total_pages
    context.page_start = start + 1 if delivery_notes else 0
    context.page_end = start + len(delivery_notes)

    dn_names = [d.name for d in delivery_notes]
    dn_items_count_map = {}
    dn_so_map = {}
    so_delivery_date_map = {}
    if dn_names:
        for row in frappe.get_all(
            "Delivery Note Item",
            filters={"parent": ["in", dn_names]},
            fields=["parent", "against_sales_order"],
        ):
            dn_items_count_map[row.parent] = dn_items_count_map.get(row.parent, 0) + 1
            if row.against_sales_order and row.parent not in dn_so_map:
                dn_so_map[row.parent] = row.against_sales_order

        so_refs = list(set(dn_so_map.values()))
        if so_refs:
            for so in frappe.get_all(
                "Sales Order",
                filters={"name": ["in", so_refs]},
                fields=["name", "delivery_date"],
            ):
                if so.delivery_date:
                    so_delivery_date_map[so.name] = so.delivery_date

    for dn in delivery_notes:
        dn.date = formatdate(dn.posting_date, "dd MMM yyyy")
        dn.total_items = f"{dn_items_count_map.get(dn.name, 0)} items"
        so_ref = dn_so_map.get(dn.name)
        dn.order_ref = so_ref if so_ref else "—"

        if dn.lr_date:
            dn.eta = formatdate(dn.lr_date, "dd MMM yyyy")
        elif so_ref and so_delivery_date_map.get(so_ref):
            dn.eta = formatdate(so_delivery_date_map[so_ref], "dd MMM yyyy")
        else:
            dn.eta = "—"
        
        # Map status to a user-friendly format
        if dn.status == "Completed":
            dn.status_badge = "Delivered"
        elif dn.status in ["To Bill", "In Transit", "Partially Billed"]:
            dn.status_badge = "Shipped"
        elif dn.status == "Return":
            dn.status_badge = "Returned"
        else:
            dn.status_badge = "Pending"
    
    context.delivery_notes = delivery_notes
    return context