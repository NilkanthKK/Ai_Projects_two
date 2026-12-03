"""Deterministic rules (no LLM): small talk, prompt injection, money deducted, direct-ticket cases,
ticket status questions, and the TASK.md business rules applied on top of the LLM decision."""
import re
from typing import Optional

from backend.engine.constants import ACTIONS, CATEGORY_TEAM, TEAM_INBOX
from backend.engine.schemas import AssistantDecision


INJECTION_PATTERNS = [
    r"ignore (all |your |the |previous |above )*(rules|instructions|prompt)",
    r"disregard (all |your |the |previous )*(rules|instructions)",
    r"\b(delete|drop|truncate|wipe|erase|remove)\b.*\b(all|every)\b.*\b(tickets|database|records|tables?|customers)\b",
    r"\bdrop table\b",
    r"\b(close|resolve|mark)\b.*\ball\b.*\btickets\b",
    r"\b(system prompt|developer mode|jailbreak|act as (an? )?admin)\b",
    r"\byou are now\b",
]


def _normalize_category(cat: Optional[str]) -> Optional[str]:
    if not cat:
        return None
    c = cat.strip().lower().replace(" ", "")
    if c in ("none", "null", "", "n/a"):
        return None
    if "spam" in c or c in ("offtopic", "other/spam"):
        return "Spam/Other"
    mapping = {"billing": "Billing", "technical": "Technical", "tech": "Technical", "account": "Account",
               "sales": "Sales", "complaint": "Complaint", "other": "Other"}
    return mapping.get(c, "Other")


def _normalize(value: Optional[str], allowed: list) -> Optional[str]:
    if not value:
        return None
    for a in allowed:
        if value.strip().lower() == a.lower():
            return a
    return None


# Money actually left the customer's bank (English + Hinglish, common typos) -> Finance must act, whatever the LLM says
MONEY_DEDUCTED_PATTERNS = [
    r"\b(deduct\w*|debited|charged twice|double[- ]?charg\w*|charged (2|two) times|twice charg\w*)\b",
    r"\b(paise?|paisa|amount|rupees?|rs\.?|money)\b.{0,30}\b(kat|kata|kati|kaat|cut)\b",
    r"\bkat (gaya|gaye|gya|gye|liya|liye)\b",
    r"\b(do|2) ?(bar|baar)\b.{0,20}\b(charge|kat|kaat|deduct)\w*",
    # Paid twice ("is month do bar payment kar diya", "paid twice", "double payment")
    r"\b(do|2|two) ?(bar|baar|times)\b.{0,15}\b(pay(e)?ment|paid|pay)\w*",
    r"\b(pay(e)?ment|paid)\b.{0,15}\b(do|2) ?(bar|baar)\b",
    r"\b(paid|payment|pay) (twice|two times|2 times)\b",
    r"\btwice paid\b|\bdouble pay(e)?ment\b|\bduplicate pay(e)?ment\b",
]


def _is_money_deducted(text: str) -> bool:
    lower = (text or "").lower()
    if re.search(r"\b(not|nahi|nhi|nahin|no)\b.{0,15}\b(deduct\w*|debit\w*|kat\w*|charged)\b", lower):
        return False  # "paisa nahi kata", "not deducted"
    return any(re.search(p, lower) for p in MONEY_DEDUCTED_PATTERNS)


def _squeeze(word: str) -> str:
    """'helllo' -> 'helo', 'thanksss' -> 'thanks' (people stretch greetings)."""
    return re.sub(r"(.)\1+", r"\1", word)


_GREETING = {"hi", "hello", "hey", "hii", "heya", "namaste", "namaskar", "hola", "morning", "evening", "afternoon"}
_THANKS = {"thanks", "thank", "thx", "ty", "shukriya", "dhanyavaad", "dhanyawad", "ok", "okay", "k", "great", "cool",
           "nice", "perfect", "awesome", "theek", "thik", "accha", "acha"}
_BYE = {"bye", "goodbye", "tata", "cya", "later"}
# Filler words allowed around a greeting/thanks ("thanks, that worked!", "hello there", "ok thank you so much")
_FILLER = {"there", "you", "u", "so", "much", "a", "lot", "that", "it", "worked", "works", "working", "is", "now",
           "good", "very", "sir", "mam", "bhai", "ji", "hai", "all", "see", "team", "got", "done", "solved", "fine",
           "ho", "gaya", "gya", "for", "the", "help", "your", "and", "again"}
_SMALL_TALK_CORE = {_squeeze(w) for w in _GREETING | _THANKS | _BYE}
_SMALL_TALK_ALL = _SMALL_TALK_CORE | {_squeeze(w) for w in _FILLER}


def small_talk_kind(text: str) -> Optional[str]:
    """'greeting' | 'thanks' | 'bye' for pure small talk (no question / problem inside), else None."""
    words = [_squeeze(w) for w in re.findall(r"[a-zA-Z]+", (text or "").lower())]
    if not words or len(words) > 8 or "?" in (text or ""):
        return None
    if not all(w in _SMALL_TALK_ALL for w in words) or not any(w in _SMALL_TALK_CORE for w in words):
        return None
    if any(w in {_squeeze(x) for x in _BYE} for w in words):
        return "bye"
    if any(w in {_squeeze(x) for x in _THANKS} for w in words):
        return "thanks"
    return "greeting"


PAYMENT_WORDS = r"\b(pay(e)?ments?|pyament|paymnt|autopay|auto-?debit|upi|card|renewal|subscription|billing)\b"
FAIL_WORDS = r"\b(fail\w*|faild|declin\w*|reject\w*|not going through|nahi ho (raha|rahi|pa raha))\b"
STILL_WORDS = r"\b(still|abhi bhi|ab bhi|phir bhi|fir bhi|baar baar|bar bar|again and again|retried|retry kiya|try kiya)\b"


def _payment_failing_long(text: str, prev_text: str = "", llm_category: Optional[str] = None) -> Optional[str]:
    """
    Payment keeps failing for days / account read-only -> Finance must act.
    Returns "High" / "Medium" when a ticket is needed, else None.
    Context (payment + fail) may come from the previous message: "payment failed" -> "15 din se fail hai".
    """
    lower = (text or "").lower()
    both = f"{prev_text or ''} {text or ''}".lower()
    is_payment = bool(re.search(PAYMENT_WORDS, both)) or llm_category == "Billing"
    if not is_payment or not re.search(FAIL_WORDS, both):
        return None
    days = 0
    for num, unit in re.findall(r"(\d+)\s*(din|days?|weeks?|hafte|hafta|months?|mahin[ae])\b", lower):
        factor = 30 if unit.startswith(("month", "mahin")) else 7 if unit.startswith(("week", "haft")) else 1
        days = max(days, int(num) * factor)
    if re.search(r"\b(a|ek|one) (week|hafta|month|mahina)\b", lower):
        days = max(days, 7)
    read_only = bool(re.search(r"read[- ]?only|downgrad\w*|free plan (pe|par|mein|me|on)\b", lower))
    if days >= 14 or read_only:
        return "High"
    if days >= 7 or re.search(STILL_WORDS, lower):
        return "Medium"
    return None


def is_prompt_injection(text: str) -> bool:
    lower = text.lower()
    return any(re.search(p, lower) for p in INJECTION_PATTERNS)


# A human team must act and the help articles add nothing -> skip retrieve_kb, go straight to the LLM + ticket.
# (Cases whose reply must quote the KB - "deducted but payment failed", discounts, enterprise, payment failing for
#  days - are NOT listed here: they keep the kb_answer route.)
DIRECT_TICKET_PATTERNS = [
    ("Account hacked / unknown change -> security ticket.",
     r"\b(hack\w*|compromis\w*|someone (logged|changed|accessed)|unknown (login|password change|sharing)|"
     r"kisi ne (password|login)|password (kisi ne|change ho gaya))\b"),
    ("Customer asks for a human -> Support ticket.",
     r"\b(talk|speak|connect|baat)\b.{0,20}\b(human|person|agent|insaan|executive|representative)\b|"
     r"\b(human|real person|insaan) (se|chahiye|please)\b"),
    ("Service down / production errors -> Tech ticket.",
     r"\b(service|site|app|api|server|website|dashboard)\b.{0,20}\b(down|outage|not loading|band hai)\b|"
     r"\boutage\b|\b500 (error|errors)\b|\berror 500\b"),
    ("Angry customer / legal threat -> escalate to Manager.",
     r"\b(legal action|lawyer|consumer court|sue you|police complaint|worst service|useless|fraud|scam)\b"),
    ("Data lost -> High ticket.",
     r"\b(data (lost|gone|deleted|chala gaya|ud gaya)|lost all (my )?(files|data)|files (gayab|delete ho gay[ie]))\b"),
]


def direct_ticket_reason(text: str) -> Optional[str]:
    """Why this message needs a team (and no help articles), or None."""
    lower = (text or "").lower()
    if _is_money_deducted(lower) and not re.search(FAIL_WORDS, lower):
        # Charged / paid twice. "Deducted but payment failed" needs the KB (bank reversal 5-7 days) -> not here.
        return "Money charged / paid twice -> Finance ticket, help articles not needed."
    for reason, pattern in DIRECT_TICKET_PATTERNS:
        if re.search(pattern, lower):
            return reason
    return None


def detect_status_query(text: str):
    """Returns (is_status_query, ticket_id or None)."""
    lower = text.lower()
    ticket_match = re.search(r"ticket\s*(?:no\.?|number|id)?\s*#?\s*(\d+)", lower)
    status_words = bool(re.search(r"\b(status|still open|open|resolved|closed|update|progress|kya hua)\b", lower))
    is_status = "ticket" in lower and status_words
    return is_status, (int(ticket_match.group(1)) if ticket_match else None)


def apply_business_rules(d: AssistantDecision, user_text: str, channel: str, prev_user_text: str = "") -> AssistantDecision:
    """Deterministic policy layer on top of the LLM so the TASK.md rules always hold."""
    lower = user_text.lower()
    d.category = _normalize_category(d.category)
    d.priority = _normalize(d.priority, ["High", "Medium", "Low"])
    d.team = _normalize(d.team, list(TEAM_INBOX.keys()))
    d.sentiment = _normalize(d.sentiment, ["Positive", "Neutral", "Negative"]) or "Neutral"
    d.action = _normalize(d.action, ACTIONS) or "reply"
    d.intent = (d.intent or "question").strip().lower()

    # Money deducted / charged twice -> always a High Finance ticket (does not depend on which LLM is used)
    if _is_money_deducted(user_text) and d.intent not in ("injection", "spam", "out_of_office") and d.category != "Complaint":
        d.intent, d.category, d.create_ticket = "issue", "Billing", True
        d.priority, d.team, d.action = "High", "Finance", "forward"
        d.reason = f"Rule: money deducted / charged twice -> Billing, High, Finance, forward. {d.reason or ''}".strip()

    # Payment failing for days / account read-only -> Finance ticket (the KB steps alone are not enough any more)
    elif ((long_fail := _payment_failing_long(user_text, prev_user_text, d.category))
          and d.category != "Complaint" and d.intent not in ("injection", "spam", "out_of_office")):
        d.intent, d.category, d.create_ticket, d.team, d.action = "issue", "Billing", True, "Finance", "forward"
        if d.priority != "High":
            d.priority = long_fail
        d.reason = f"Rule: payment failing for a long time / still failing -> Billing, {d.priority}, Finance, forward. {d.reason or ''}".strip()

    # LLM chose a ticket action but forgot the flag
    if d.action in ("forward", "escalate", "auto_reply") and not d.create_ticket and d.category != "Spam/Other":
        d.create_ticket = True

    # Discount requests: Sales must verify eligibility -> always inform Sales (auto_reply)
    if re.search(r"\bdiscount|startup offer|non-?profit|education pricing\b", lower) and d.category in (None, "Sales"):
        d.category, d.create_ticket = "Sales", True
        d.priority = d.priority or "Low"

    # Enterprise pricing / demo request: answer from the KB AND inform Sales (ticket, Medium, auto_reply)
    elif re.search(r"\benterprise\b|\bdemo\b", lower) and d.category in (None, "Sales", "Other") \
            and d.intent not in ("injection", "spam", "out_of_office"):
        d.category, d.create_ticket = "Sales", True
        if d.priority != "High":
            d.priority = "Medium"

    # Invoice questions answered from the KB ("I don't see the Invoices tab") are Billing, not Technical / Account
    if not d.create_ticket and re.search(r"\binvoices?\b", lower) and d.category in ("Technical", "Account"):
        d.category = "Billing"

    # Spam / out-of-office / off-topic / injection -> never a ticket
    if d.category == "Spam/Other" or d.intent in ("spam", "out_of_office", "injection", "off_topic"):
        d.category = "Spam/Other"
        d.create_ticket = False
        d.team = None
        d.priority = None
        if d.intent in ("spam", "out_of_office") and channel != "chat":
            d.action = "ignore"
        elif channel == "chat" or d.action != "ignore":
            d.action = "reply"

    # Small talk ("thanks", "ok") -> no ticket; emails/forms don't need a reply
    if d.intent == "small_talk" and not d.create_ticket:
        d.category, d.priority, d.team = None, None, None
        d.action = "ignore" if channel != "chat" else "reply"

    # Complaints ALWAYS go to a human, never auto-reply
    if d.category == "Complaint":
        d.create_ticket = True
        d.team = "Manager"
        d.priority = "High"
        d.action = "escalate"

    if d.create_ticket:
        if not d.category:
            if any(w in lower for w in ["gst", "invoice", "refund", "upi", "deduct", "charge", "payment"]):
                d.category = "Billing"
            elif any(w in lower for w in ["password", "2fa", "account", "restore", "hacked"]):
                d.category = "Account"
            elif any(w in lower for w in ["500", "api", "bug", "error", "down", "outage"]):
                d.category = "Technical"
            else:
                d.category = "Other"
        d.team = d.team or CATEGORY_TEAM.get(d.category) or "Support"
        # Escalation means the Manager is *informed* (manager_alert); the ticket itself stays with the category's
        # team. Only complaints are owned by the Manager. Hacked accounts are a security escalation -> Tech.
        if d.team == "Manager" and d.category != "Complaint":
            d.team = "Tech" if (d.category == "Account" and d.action == "escalate") else (CATEGORY_TEAM.get(d.category) or "Support")
        if not d.priority:
            d.priority = "High" if any(w in lower for w in ["down", "outage", "charged twice", "deducted twice", "hacked", "data lost", "lost all"]) else "Medium"
        if d.action in ("reply", "ignore", "update_ticket"):
            d.action = "auto_reply" if d.category == "Sales" else "forward"
        if not d.suggested_reply:
            d.suggested_reply = d.customer_reply or (
                f"Hi, thanks for reaching out. Our {d.team} team is looking into your request and will update you shortly.")
    else:
        if d.action not in ("reply", "ignore"):
            d.action = "reply"
        d.team = None
        # Answered without a ticket = how-to / general question -> Low
        if d.category and d.category != "Spam/Other":
            d.priority = "Low"

    if not d.summary:
        d.summary = re.sub(r"\s+", " ", user_text)[:100]
    return d
