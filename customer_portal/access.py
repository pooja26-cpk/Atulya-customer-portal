import frappe

# host -> roles allowed on that host (None = any logged-in user)
HOST_ROLES = {
    "crm.theatulya.com": {"Sales Manager", "Sales User"},
    "hr.theatulya.com": {"HR Manager", "HR User"},
    "customer.theatulya.com": {"Customer"},
    "erp.theatulya.com": None,
}

ALWAYS_ALLOWED_ROLES = {"System Manager"}


def check_host_access():
    host = (frappe.request.host or "").split(":")[0].lower()
    allowed = HOST_ROLES.get(host)
    user = frappe.session.user

    if allowed is None or user in ("Guest", "Administrator"):
        return

    roles = set(frappe.get_roles(user))
    if not roles & (allowed | ALWAYS_ALLOWED_ROLES):
        frappe.throw("You don't have access to this portal.", frappe.PermissionError)