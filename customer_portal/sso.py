import frappe

ALLOWED_HOSTS = {
    "erp.theatulya.com", "crm.theatulya.com",
    "hr.theatulya.com", "customer.theatulya.com",
}


@frappe.whitelist(allow_guest=True)
def consume(token, next="/app"):
    key = f"sso_handoff:{token}"
    user = frappe.cache.get_value(key)
    frappe.cache.delete_value(key)  # single use
    host = frappe.request.host.split(":")[0].lower()

    if not user or host not in ALLOWED_HOSTS:
        frappe.local.response["type"] = "redirect"
        frappe.local.response["location"] = "/login"
        return

    if not next.startswith("/") or next.startswith("//"):  # no open redirects
        next = "/app"

    frappe.local.login_manager.login_as(user)
    frappe.local.response["type"] = "redirect"
    frappe.local.response["location"] = next


def on_session_creation(login_manager):
    is_login = (
        frappe.form_dict.get("cmd") == "login"
        or (frappe.request and frappe.request.path == "/api/method/login")
    )
    if is_login and not frappe.cache.hget("redirect_after_login", login_manager.user):
        frappe.cache.hset("redirect_after_login", login_manager.user, "/go")