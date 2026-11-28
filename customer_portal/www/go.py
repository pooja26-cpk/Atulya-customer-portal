import frappe
from urllib.parse import quote

# priority order: first matching role wins
TARGETS = [
    ("System Manager", "erp.theatulya.com", "/app"),
    ("Sales Manager",  "crm.theatulya.com", "/crm"),
    ("Sales User",     "crm.theatulya.com", "/crm"),
    ("HR Manager",     "hr.theatulya.com",  "/app"),
    ("HR User",        "hr.theatulya.com",  "/app"),
    ("Customer",       "customer.theatulya.com", "/portal"),
]


def get_context(context):
    context.no_cache = 1
    user = frappe.session.user
    if user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/go"
        raise frappe.Redirect

    roles = set(frappe.get_roles(user))
    target = next((t for t in TARGETS if t[0] in roles), None)
    if not target:
        frappe.throw("No workspace is assigned to your account.", frappe.PermissionError)

    _, host, path = target
    current = frappe.request.host.split(":")[0].lower()

    if host == current:
        url = path
    else:
        token = frappe.generate_hash(length=40)
        frappe.cache.set_value(f"sso_handoff:{token}", user, expires_in_sec=60)
        url = f"https://{host}/api/method/customer_portal.sso.consume?token={token}&next={quote(path)}"

    frappe.local.flags.redirect_location = url
    raise frappe.Redirect