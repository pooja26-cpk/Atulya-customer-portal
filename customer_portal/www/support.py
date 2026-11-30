import frappe
from frappe.utils import formatdate
from .get_base_context import get_base_context

def get_context(context):
    context = get_base_context(context)
    context.title = "Support"
    context.pathname = "/support"
    
    if not context.get('customer_id') or context.customer_id == "Not Linked":
        context.open_tickets = []
        return context
        
    page_size = 15
    try:
        page = max(1, int(frappe.form_dict.get("page", 1)))
    except (ValueError, TypeError):
        page = 1

    total_tickets_count = frappe.db.count("Customer Support Request", filters={"customer": context.customer_id})
    total_pages = max(1, (total_tickets_count + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size

    issues = frappe.get_all(
        "Customer Support Request",
        filters={"customer": context.customer_id},
        fields=["name", "subject", "status", "creation"],
        order_by="creation desc",
        limit_start=start,
        limit_page_length=page_size
    )

    context.total_tickets_count = total_tickets_count
    context.page = page
    context.total_pages = total_pages
    context.page_start = start + 1 if issues else 0
    context.page_end = start + len(issues)

    for issue in issues:
        issue.formatted_date = formatdate(issue.creation, "dd MMM yy")
        if issue.status in ["Open", "In Progress"]:
            issue.status_badge = issue.status
            issue.status_color = "warning"
        elif issue.status in ["Resolved", "Closed"]:
            issue.status_badge = issue.status
            issue.status_color = "success"
        else:
            issue.status_badge = issue.status
            issue.status_color = "neutral"
            
    context.open_tickets = issues
    return context
