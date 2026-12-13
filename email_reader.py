import imaplib
import email
import re
import time
from email.header import decode_header
from email.utils import parsedate_to_datetime

IMAP_SERVERS = {
    "gmail.com": "imap.gmail.com",
    "googlemail.com": "imap.gmail.com",
    "outlook.com": "outlook.office365.com",
    "hotmail.com": "outlook.office365.com",
    "live.com": "outlook.office365.com",
    "yahoo.com": "imap.mail.yahoo.com",
}


def guess_imap_server(email_address: str) -> str:
    domain = email_address.split("@")[-1].lower()
    return IMAP_SERVERS.get(domain, f"imap.{domain}")


def _decode(value):
    if not value:
        return ""
    parts = decode_header(value)
    out = ""
    for text, enc in parts:
        if isinstance(text, bytes):
            try:
                out += text.decode(enc or "utf-8", errors="ignore")
            except Exception:
                out += text.decode("utf-8", errors="ignore")
        else:
            out += text
    return out


def _extract_body(msg):
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    return part.get_payload(decode=True).decode(errors="ignore")
                except Exception:
                    pass
            if ctype == "text/html":
                try:
                    html = part.get_payload(decode=True).decode(errors="ignore")
                    return re.sub(r"<[^>]+>", " ", html)
                except Exception:
                    pass
        return ""
    try:
        return msg.get_payload(decode=True).decode(errors="ignore")
    except Exception:
        return ""


CODE_KEYWORDS = [
    "verification", "code", "otp", "رمز", "كود", "التحقق",
    "confirm", "pin", "login", "sign in", "تأكيد", "verify",
]


def _looks_like_code(text: str):
    if not text:
        return None, None
    lowered = text.lower()
    if not any(k in lowered for k in CODE_KEYWORDS):
        return None, None
    for match in re.finditer(r"\b(\d{4,8})\b", text):
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 80)
        snippet = text[start:end].strip().replace("\n", " ")
        return match.group(1), snippet
    return None, None


def fetch_latest_code(imap_server, email_address, app_password, since_seconds=300):
    try:
        mail = imaplib.IMAP4_SSL(imap_server)
        mail.login(email_address, app_password)
        mail.select("INBOX")

        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data[0]:
            mail.logout()
            return None

        ids = data[0].split()
        if not ids:
            mail.logout()
            return None

        ids = ids[-10:][::-1]
        now = time.time()

        for msg_id in ids:
            status, msg_data = mail.fetch(msg_id, "(RFC822)")
            if status != "OK":
                continue

            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            try:
                dt = parsedate_to_datetime(msg.get("Date"))
                msg_ts = dt.timestamp()
            except Exception:
                msg_ts = now

            if now - msg_ts > since_seconds:
                continue

            body = _extract_body(msg)
            code, snippet = _looks_like_code(body)
            if not code:
                continue

            try:
                mail.store(msg_id, "+FLAGS", "\\Seen")
            except Exception:
                pass

            uid = msg.get("Message-ID", str(msg_id))
            mail.logout()
            return {
                "code": code,
                "snippet": snippet,
                "subject": _decode(msg.get("Subject")),
                "from": _decode(msg.get("From")),
                "uid": uid,
                "timestamp": int(msg_ts),
            }

        mail.logout()
        return None
    except Exception as e:
        print(f"[IMAP] Error: {e}")
        return None