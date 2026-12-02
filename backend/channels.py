import os
import json
import email
from email import policy
import email.utils
from backend.graph.runner import process_message

EMAILS_DIR = "./data/sample_emails"
FORMS_FILE = "./data/sample_forms.json"


def _thread_root(msg_id: str, in_reply_to: str, references: str) -> str:
    """Root Message-ID of the thread: first References entry, else In-Reply-To, else own Message-ID."""
    if references:
        return references.split()[0]
    return in_reply_to or msg_id


def parse_eml(filepath: str) -> dict:
    with open(filepath, "rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)

    raw_sender = msg.get("From", "")
    # Clean email address (e.g. 'Rahul Mehta <rahul.mehta@gmail.com>' -> 'rahul.mehta@gmail.com')
    _, sender_email = email.utils.parseaddr(raw_sender)
    clean_sender = (sender_email or raw_sender).strip().lower()

    msg_id = msg.get("Message-ID", "").strip()
    in_reply_to = msg.get("In-Reply-To", "").strip()
    references = msg.get("References", "").strip()
    auto_submitted = msg.get("Auto-Submitted", "no").strip().lower() != "no"

    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                body = part.get_content()
                break
    else:
        body = msg.get_content()

    return {
        "sender": clean_sender,
        "subject": msg.get("Subject", ""),
        "body": body.strip(),
        "message_id": msg_id,
        "thread_id": _thread_root(msg_id, in_reply_to, references),
        "is_thread_reply": bool(in_reply_to or references),
        "auto_submitted": auto_submitted,
    }


def process_email(sender: str, subject: str, body: str, message_id: str = "", in_reply_to: str = "",
                  auto_submitted: bool = False, source: str = "user"):
    """Same rules as chat. thread_id groups the mail with earlier mails in the same thread."""
    thread_id = _thread_root(message_id, in_reply_to, in_reply_to) or f"<{sender}:{subject}>"
    return process_message(
        user_text=f"Subject: {subject}\n\n{body}",
        session_id=thread_id,
        channel="email",
        sender_email=sender,
        thread_id=thread_id,
        is_auto_reply_header=auto_submitted,
        source=source,
        subject=subject,
        is_thread_reply=bool(in_reply_to),
    )


def parse_eml_file(filepath: str, source: str = "user"):
    e = parse_eml(filepath)
    return process_message(
        user_text=f"Subject: {e['subject']}\n\n{e['body']}",
        session_id=e["thread_id"],
        channel="email",
        sender_email=e["sender"],
        thread_id=e["thread_id"],
        is_auto_reply_header=e["auto_submitted"],
        source=source,
        subject=e["subject"],
        is_thread_reply=e["is_thread_reply"],
    )


def process_form(item: dict, source: str = "user"):
    clean_email = item["email"].strip().lower()
    return process_message(
        user_text=f"Subject: {item['subject']}\nMessage: {item['message']}",
        session_id=f"form_{clean_email}",
        channel="form",
        sender_email=clean_email,
        source=source,
        subject=item["subject"],
    )


def load_forms(filepath: str = FORMS_FILE):
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def process_all_emails(folder=EMAILS_DIR, source: str = "user"):
    results = []
    for fname in sorted(os.listdir(folder)):
        if fname.endswith(".eml"):
            res = parse_eml_file(os.path.join(folder, fname), source=source)
            res["file"] = fname
            results.append(res)
    return results


def process_all_forms(filepath=FORMS_FILE, source: str = "user"):
    results = []
    for item in load_forms(filepath):
        res = process_form(item, source=source)
        res["form_id"] = item["id"]
        results.append(res)
    return results
