"""Categories, teams and actions used by the rules and the ticket routing."""


CATEGORIES = ["Billing", "Technical", "Account", "Sales", "Complaint", "Other", "Spam/Other"]
CATEGORY_TEAM = {
    "Billing": "Finance",
    "Technical": "Tech",
    "Account": "Support",
    "Sales": "Sales",
    "Complaint": "Manager",
    "Other": "Support",
    "Spam/Other": None,
}
# Simulated team inboxes (nothing is really sent)
TEAM_INBOX = {
    "Finance": "finance@acmecloud.internal",
    "Tech": "tech@acmecloud.internal",
    "Support": "support@acmecloud.internal",
    "Sales": "sales@acmecloud.internal",
    "Manager": "manager@acmecloud.internal",
}
ACTIONS = ["reply", "auto_reply", "forward", "escalate", "ignore", "update_ticket"]
