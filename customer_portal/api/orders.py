import frappe
from .dashboard import _get_customer

@frappe.whitelist()
def get_orders(status=None, from_date=None, to_date=None):
    cust = _get_customer()

    filters = {"customer": cust, "docstatus": 1}
    if from_date: filters["transaction_date"] = [">=", from_date]
    if to_date:   filters["transaction_date"] = ["<=", to_date]
    if status:    filters["status"] = status

    return frappe.get_all("Sales Order", filters=filters,
        fields=["name", "transaction_date", "status",
                "grand_total", "total_qty"],
        order_by="transaction_date desc", page_length=50)

import json

@frappe.whitelist()
def search_items(query=""):
    _get_customer() # Security check
    filters = {"disabled": 0, "is_sales_item": 1}
    if query:
        filters["item_code"] = ["like", f"%{query}%"]
        
    items = frappe.get_all("Item", filters=filters, fields=["item_code", "item_name"], limit=20)
    if query and not items:
        # Also try by item name
        items = frappe.get_all("Item", filters={"disabled": 0, "is_sales_item": 1, "item_name": ["like", f"%{query}%"]}, fields=["item_code", "item_name"], limit=20)
    return items

def _get_company():
    return (frappe.defaults.get_user_default("Company")
            or frappe.db.get_single_value("Global Defaults", "default_company"))


class _as_admin:
    """Pricing engine reads Item / Pricing Rule / Promotional Scheme, portal users cannot.
    Customer is already verified by _get_customer() before this is used.
    frappe.set_user() wipes session.sid, session.data (csrf token) and form_dict,
    so everything is saved and restored here to keep the portal session intact."""
    def __enter__(self):
        sess = frappe.local.session
        self._saved = {
            "user": sess.user, "sid": sess.sid, "data": sess.data,
            "form_dict": frappe.local.form_dict,
        }
        frappe.set_user("Administrator")

    def __exit__(self, *a):
        frappe.set_user(self._saved["user"])
        sess = frappe.local.session
        sess.sid = self._saved["sid"]
        sess.data = self._saved["data"]
        frappe.local.form_dict = self._saved["form_dict"]


def _build_pricing_doc(cust, items, order_date=None):
    """Unsaved Sales Order run through ERPNext's own engine, so Item Price,
    Pricing Rule and Promotional Scheme (it generates Pricing Rules) all apply,
    exactly like the desk Sales Order / Sales Invoice form."""
    so = frappe.new_doc("Sales Order")
    so.customer = cust
    so.company = _get_company()
    so.transaction_date = order_date or frappe.utils.nowdate()
    so.delivery_date = so.transaction_date

    default_tax_template = frappe.db.get_value("Sales Taxes and Charges Template", {"is_default": 1})
    if default_tax_template:
        so.taxes_and_charges = default_tax_template

    for it in items:
        row = {"item_code": it.get("item_code"), "qty": float(it.get("qty") or 0), "delivery_date": so.delivery_date}
        if it.get("uom"):
            row["uom"] = it.get("uom")
        so.append("items", row)

    so.flags.ignore_permissions = True
    so.run_method("set_missing_values")
    so.run_method("calculate_taxes_and_totals")

    # transaction level rules (e.g. discount on grand total / qty slab on whole doc)
    try:
        from erpnext.accounts.doctype.pricing_rule.utils import apply_pricing_rule_on_transaction
        apply_pricing_rule_on_transaction(so)
        so.run_method("calculate_taxes_and_totals")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Portal: transaction pricing rule preview")
    return so


@frappe.whitelist()
def get_order_pricing(order_data):
    """Live price preview for the New Order page. Rate is never taken from the browser."""
    cust = _get_customer()  # Security check
    if isinstance(order_data, str):
        order_data = json.loads(order_data)

    lines = [i for i in (order_data.get("items") or []) if i.get("item_code") and float(i.get("qty") or 0) > 0]
    if not lines:
        return {"items": [], "free_items": [], "taxes": [], "net_total": 0, "total_taxes": 0, "grand_total": 0}

    with _as_admin():
        so = _build_pricing_doc(cust, lines, order_data.get("order_date"))

    paid, free = [], []
    for d in so.items:
        row = {
            "item_code": d.item_code,
            "item_name": d.item_name,
            "qty": d.qty,
            "uom": d.uom,
            "price_list_rate": d.price_list_rate or 0,
            "discount_percentage": d.discount_percentage or 0,
            "discount_amount": d.discount_amount or 0,
            "rate": d.rate or 0,
            "amount": d.amount or 0,
            "pricing_rules": d.pricing_rules or "",
        }
        (free if d.is_free_item else paid).append(row)

    return {
        "items": paid,  # same order as the lines sent
        "free_items": free,
        "taxes": [{"description": t.description, "amount": t.tax_amount} for t in so.get("taxes", [])],
        "net_total": so.net_total or so.total or 0,
        "total_taxes": so.total_taxes_and_charges or 0,
        "discount_amount": so.discount_amount or 0,
        "grand_total": so.grand_total or 0,
    }


@frappe.whitelist()
def get_item_details(item_code, qty=1, uom=None):
    cust = _get_customer()  # Security check
    item = frappe.get_doc("Item", item_code)

    with _as_admin():
        so = _build_pricing_doc(cust, [{"item_code": item_code, "qty": qty or 1, "uom": uom}])
    row = so.items[0] if so.items else None
    rate = (row.rate if row else 0) or 0

    if not rate:
        # last resort, no Item Price and no pricing rule matched
        rate = getattr(item, "standard_rate", 0) or 0

    return {
        "item_code": item.item_code,
        "description": item.description or item.item_name,
        "uom": item.stock_uom,
        "rate": rate,
        "price_list_rate": (row.price_list_rate if row else 0) or 0,
        "discount_percentage": (row.discount_percentage if row else 0) or 0,
    }

@frappe.whitelist()
def place_order(order_data, save_draft=0):
    cust = _get_customer() # Security check
    
    customer_doc = frappe.get_doc("Customer", cust)
    if customer_doc.get("is_account_locked"):
        frappe.throw(f"Your account is currently locked ({customer_doc.get('lock_reason') or 'Policy Violation'}). Please contact support to place new orders.")
        
    # Check if the customer has any credit limit defined. If not, force save as draft for commercial credit check.
    has_credit_limit = False
    for cl in customer_doc.get("credit_limits", []):
        if cl.credit_limit and float(cl.credit_limit) > 0:
            has_credit_limit = True
            break
            
    if not has_credit_limit:
        save_draft = 1
    
    if isinstance(order_data, str):
        order_data = json.loads(order_data)
        
    so = frappe.new_doc("Sales Order")
    so.customer = cust
    so.company = _get_company()
    so.transaction_date = order_data.get("order_date")
    so.delivery_date = order_data.get("expected_delivery")
    so.order_type = "Shopping Cart"  # marks portal orders for the salesman notification
    so.customer_address = order_data.get("billing_address")
    so.shipping_address_name = order_data.get("shipping_address")
    
    # Dynamically fetch the default taxes and charges template
    default_tax_template = frappe.db.get_value("Sales Taxes and Charges Template", {"is_default": 1})
    if default_tax_template:
        so.taxes_and_charges = default_tax_template
    
    for item in order_data.get("items", []):
        if not item.get("item_code") or not float(item.get("qty", 0)):
            continue
        so.append("items", {
            "item_code": item.get("item_code"),
            "qty": item.get("qty"),
            "uom": item.get("uom")
            # no rate: Item Price / Pricing Rule / Promotional Scheme applied by ERPNext on insert
        })
        
    if not so.get("items"):
        frappe.throw("Please add at least one valid item.")
        
    # ERPNext v16 + india_compliance check the *session user's* "select" permission on the
    # tax template etc. during validate (ignore_permissions flag is not honoured there).
    # Customer is already verified above, so insert as Administrator and keep the portal user as owner.
    portal_user = frappe.session.user
    with _as_admin():
        so.insert(ignore_permissions=True)
        so.owner = portal_user
        so.db_set("owner", portal_user, update_modified=False)

    # Add notes if provided
    notes = order_data.get("notes")
    if notes:
        so.add_comment("Comment", text=notes)
        
    no_credit_limit = not has_credit_limit
        
    if not int(save_draft) and not no_credit_limit:
        # If it breaches credit limit, hold off on submitting it
        if so.get("requires_advance_payment") or so.get("credit_limit_breached"):
            return {
                "name": so.name,
                "requires_advance_payment": so.get("requires_advance_payment", 0),
                "credit_limit_breached": so.get("credit_limit_breached", 0),
                "credit_breach_reason": so.get("credit_breach_reason", ""),
                "no_credit_limit": no_credit_limit,
                "status": "Draft"
            }
        else:
            with _as_admin():
                so.submit()
                so.reload()
            
    return {
        "name": so.name,
        "requires_advance_payment": so.get("requires_advance_payment", 0),
        "credit_limit_breached": so.get("credit_limit_breached", 0),
        "no_credit_limit": no_credit_limit,
        "status": "Submitted" if not int(save_draft) and not no_credit_limit else "Draft"
    }

@frappe.whitelist()
def approve_order(order_name):
    cust = _get_customer()
    
    so = frappe.get_doc("Sales Order", order_name)
    if so.customer != cust:
        frappe.throw("Not Authorized", frappe.PermissionError)
        
    if so.docstatus != 0:
        frappe.throw("Order is not in Pending Approval state")
        
    so.customer_approval_status = "Approved"
    so.flags.ignore_permissions = True
    with _as_admin():
        so.submit()
    return "Success"
    
@frappe.whitelist()
def reject_order(order_name, reason=""):
    cust = _get_customer()
    
    so = frappe.get_doc("Sales Order", order_name)
    if so.customer != cust:
        frappe.throw("Not Authorized", frappe.PermissionError)
        
    if so.docstatus != 0:
        frappe.throw("Order is not in Pending Approval state")
        
    frappe.delete_doc("Sales Order", order_name, ignore_permissions=True)
    return "Success"

@frappe.whitelist(allow_guest=True)
def download_neat_pdf(order_name):
    # Authenticate via custom portal login logic if needed, 
    # but frappe web handles session if user is logged in
    from customer_portal.www.order_detail import get_context
    context = frappe._dict()
    
    # Temporarily set form_dict name so get_context can read it
    frappe.form_dict.name = order_name
    
    try:
        context = get_context(context)
    except Exception:
        frappe.throw("Not Authorized or Order not found", frappe.PermissionError)
        
    html = frappe.render_template("customer_portal/templates/order_print_format.html", context)
    
    frappe.local.response.filename = f"Order-{order_name}.pdf"
    frappe.local.response.filecontent = frappe.utils.pdf.get_pdf(html)
    frappe.local.response.type = "pdf"

@frappe.whitelist(allow_guest=True)
def download_dn_pdf(dn_name):
    # Authenticate via custom portal login logic if needed, 
    # but frappe web handles session if user is logged in
    from customer_portal.www.dn_detail import get_context
    context = frappe._dict()
    
    # Temporarily set form_dict name so get_context can read it
    frappe.form_dict.name = dn_name
    
    try:
        context = get_context(context)
    except Exception:
        frappe.throw("Not Authorized or Delivery Note not found", frappe.PermissionError)
        
    html = frappe.render_template("customer_portal/templates/dn_print_format.html", context)
    
    frappe.local.response.filename = f"DeliveryNote-{dn_name}.pdf"
    frappe.local.response.filecontent = frappe.utils.pdf.get_pdf(html)
    frappe.local.response.type = "pdf"