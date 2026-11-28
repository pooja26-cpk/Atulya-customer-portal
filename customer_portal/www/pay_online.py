import frappe
from .get_base_context import get_base_context
from customer_portal.api.payments import create_or_get_payment_url


def get_context(context):
    context = get_base_context(context)
    if context.get("error"):
        return context

    try:
        url = create_or_get_payment_url(
            frappe.form_dict.get("dt", "Sales Invoice"),
            frappe.form_dict.get("dn"),
            context.customer_id,
        )
    except (frappe.ValidationError, frappe.PermissionError) as e:
        context.error = str(e) or "You are not permitted to pay this document."
        return context
    except Exception:
        frappe.log_error(title="Portal: payment link failed")
        context.error = "We couldn't start the online payment. Please try again or contact accounts."
        return context

    frappe.local.flags.redirect_location = url
    raise frappe.Redirect