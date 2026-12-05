"""
services/email_service.py
─────────────────────────
Sends a new-order email to the CUSTOMER and the ADMIN (sales@mtm-store.com) with
the order summary + paid/unpaid status. Guarded: if SMTP isn't configured it logs
and no-ops (never crashes order placement).

Required .env to enable:
  SMTP_HOST, SMTP_PORT (default 587), SMTP_USER, SMTP_PASS
  SMTP_FROM (default = SMTP_USER), SMTP_USE_TLS (default true)
  ORDER_EMAIL_ADMIN (default sales@mtm-store.com)
"""

import os
import re
import logging
import smtplib
import ssl
from typing import Optional
from email.message import EmailMessage

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_PAID = ("paid", "success", "accepted")
_ADMIN_EMAIL = os.getenv("ORDER_EMAIL_ADMIN", "sales@mtm-store.com")
_STORE = (os.getenv("MTM_STORE_URL") or "https://mtm-store.com").rstrip("/")


# A Google App Password is shown in the account UI as four groups of four
# lowercase letters ("abcd efgh ijkl mnop") purely for readability — the actual
# credential is the 16 characters. python-dotenv preserves those spaces (quoted
# or not) and .strip() only trims the ends, so a straight copy-paste reaches
# smtplib as a 19-character string.
_APP_PASSWORD_RE = re.compile(r"^[a-z]{4}(\s+[a-z]{4}){3}$", re.IGNORECASE)


def _normalise_password(raw: str) -> str:
    """Collapse a pasted Google App Password to its 16 characters.

    Deliberately narrow: only a value matching the exact 4×4-letter shape is
    touched. Other providers allow real spaces inside a passphrase, and silently
    rewriting those would swap one confusing auth failure for another.
    """
    value = (raw or "").strip()
    if _APP_PASSWORD_RE.match(value):
        collapsed = re.sub(r"\s+", "", value)
        logger.info(
            "SMTP_PASSWORD looked like a Google App Password with display spaces "
            "— using the %d-character value.", len(collapsed),
        )
        return collapsed
    return value


def _smtp_config() -> Optional[dict]:
    host = os.getenv("SMTP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip()
    # Accept BOTH spellings. The original code read SMTP_PASS; real .env files in
    # this project use SMTP_PASSWORD. Reading only one silently disables mail —
    # _smtp_config() returns None, every sender no-ops, and nothing looks broken
    # until somebody notices leads are not arriving.
    pwd = _normalise_password(os.getenv("SMTP_PASSWORD", "") or os.getenv("SMTP_PASS", ""))
    if not (host and user and pwd):
        missing = [
            name for name, val in
            (("SMTP_HOST", host), ("SMTP_USER", user), ("SMTP_PASSWORD", pwd))
            if not val
        ]
        logger.warning("SMTP not configured — missing %s. Email is disabled.", ", ".join(missing))
        return None
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        logger.warning("SMTP_PORT is not a number — falling back to 587")
        port = 587
    return {
        "host": host,
        "port": port,
        "user": user,
        "pwd": pwd,
        # SMTP_FROM may carry a display name: "mTm DaSh Store <support@mtm-store.com>".
        # EmailMessage accepts that form in the From header as-is.
        "from": os.getenv("SMTP_FROM", "").strip() or user,
        "tls": os.getenv("SMTP_USE_TLS", "true").strip().lower() in {"1", "true", "yes", "on"},
    }


def _send(cfg: dict, to_list: list[str], subject: str, body: str,
          reply_to: Optional[str] = None) -> None:
    msg = EmailMessage()
    msg["From"] = cfg["from"]
    msg["To"] = ", ".join(to_list)
    msg["Subject"] = subject
    # Lets the sales desk hit Reply and reach the lead rather than the mailbox
    # the app authenticates as.
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    if cfg["tls"]:
        ctx = ssl.create_default_context()
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as s:
            s.starttls(context=ctx)
            s.login(cfg["user"], cfg["pwd"])
            s.send_message(msg)
    else:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=20) as s:
            s.login(cfg["user"], cfg["pwd"])
            s.send_message(msg)


def send_order_email(db: Session, order_id: str) -> bool:
    """Email the customer + admin about a newly-placed order. Returns True if sent."""
    cfg = _smtp_config()
    if not cfg:
        logger.info("send_order_email: SMTP not configured — skipping email for %s", order_id)
        return False
    try:
        row = db.execute(
            text("""
                SELECT o.order_id, o.total_amount, o.payment_status, o.created_at,
                       COALESCE(c.name, oc.name)     AS cust_name,
                       COALESCE(c.email, oc.email)   AS cust_email,
                       COALESCE(c.mobile, oc.mobile) AS cust_mobile,
                       a.address_line, a.locality, a.landmark, a.city, a.pincode, s.name AS state_name
                FROM orders o
                LEFT JOIN customer         c  ON c.customer_id  = o.customer_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN address          a  ON a.address_id   = o.address_id
                LEFT JOIN state            s  ON s.state_id     = a.state_id
                WHERE o.order_id = :oid LIMIT 1
            """),
            {"oid": order_id},
        ).mappings().first()
        if not row:
            logger.warning("send_order_email: order %s not found", order_id)
            return False

        items = db.execute(
            text("""
                SELECT p.name AS name, oi.quantity AS qty, oi.total_price AS total
                FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
                WHERE oi.order_id = :oid
            """),
            {"oid": order_id},
        ).mappings().all()

        paid = str(row.get("payment_status") or "").lower() in _PAID
        status_label = "PAID ✅" if paid else "PAYMENT PENDING ⏳"
        amount = f"₹{float(row['total_amount']):,.0f}" if row.get("total_amount") else "—"
        name = row.get("cust_name") or "Customer"
        addr = ", ".join(str(p).strip() for p in (
            row.get("address_line"), row.get("locality"), row.get("landmark"),
            row.get("city"), row.get("state_name"), row.get("pincode")) if p and str(p).strip())
        item_lines = "\n".join(
            f"  • {it.get('name') or 'Item'} × {it.get('qty') or 1}"
            + (f"  (₹{float(it['total']):,.0f})" if it.get("total") else "")
            for it in items
        ) or "  • (items not listed)"

        body = (
            f"New order {order_id}\n\n"
            f"Status:   {status_label}\n"
            f"Amount:   {amount}\n"
            f"Customer: {name} ({row.get('cust_mobile') or '—'})\n"
            f"Address:  {addr or '—'}\n\n"
            f"Items:\n{item_lines}\n\n"
            f"Store: {_STORE}\n"
        )

        # Admin always; customer if we have a plausible email.
        cust_email = (row.get("cust_email") or "").strip()

        # Sales gets ONE shape of order mail whatever the channel. The store app
        # (mtm-store/affiliate checkouts) sends "You have got new DaSh order
        # {id} — {name}" and writes those orders straight to MySQL, so it never
        # sees the offline and AI/WhatsApp orders that reach this function —
        # which is most of them. Matching its subject means one mail per order,
        # in one format, with nothing left unannounced.
        # _one_line: the customer name now reaches a Subject: header, and a CR/LF
        # in it is header injection.
        admin_subject = f"{'Paid' if paid else 'Unpaid'}: New DaSh order {order_id} — {_one_line(name, 120)}"
        admin_body = (
            f"You have got new DaSh order {order_id} from {name} "
            f"({cust_email or 'no email'}).\n\n{body}"
        )
        _send(cfg, [_ADMIN_EMAIL], admin_subject, admin_body)
        logger.info("send_order_email: admin email sent for %s", order_id)

        if "@" in cust_email and "." in cust_email:
            cust_subject = f"Your mTm Store order {order_id} — {status_label}"
            cust_body = (
                f"Hi {name},\n\nThank you for your order!\n\n" + body
                + ("\nWe have received your payment and will dispatch soon. 🙏"
                   if paid else
                   "\nPlease complete the payment to confirm same-day dispatch. 🙏")
            )
            try:
                _send(cfg, [cust_email], cust_subject, cust_body)
                logger.info("send_order_email: customer email sent for %s", order_id)
            except Exception as exc:
                logger.warning("send_order_email: customer send failed for %s: %s", order_id, exc)
        return True
    except Exception as exc:
        logger.warning("send_order_email failed for %s: %s", order_id, exc)
        return False


# ── Sales lead from the public "Our AI Agents" page ───────────────────────────

_LEAD_EMAIL = os.getenv("LEAD_EMAIL_ADMIN", "").strip() or "sales@mtm-store.com"


def _one_line(value: str, limit: int = 200) -> str:
    """Collapse a field to a single trimmed line.

    Anything that reaches a Subject: header must not contain CR/LF — that is the
    classic header-injection vector, and this endpoint is public."""
    return " ".join(str(value or "").split())[:limit]


def send_lead_email(lead: dict) -> bool:
    """Email the sales team about a booking request. Returns True if sent.

    Deliberately mirrors send_order_email: same SMTP config, same guard-and-no-op
    when SMTP is unset, so a missing mail server can never turn into a 500 on a
    public marketing page."""
    name = _one_line(lead.get("name"), 120) or "—"
    company = _one_line(lead.get("company"), 120) or "—"
    email = _one_line(lead.get("email"), 160) or "—"
    phone = _one_line(lead.get("phone"), 40) or "—"
    biz = _one_line(lead.get("business_type"), 60) or "—"
    size = _one_line(lead.get("monthly_orders"), 60) or "—"
    # The only free-text field. Kept multi-line in the body, never in the subject.
    message = str(lead.get("message") or "").strip()[:2000] or "—"
    source = _one_line(lead.get("source"), 80) or "ai-agents page"
    received = _one_line(lead.get("received_at"), 40) or "—"

    body = (
        f"NEW BOOKING REQUEST — Our AI Agents page\n"
        f"{'=' * 52}\n\n"
        f"Name             : {name}\n"
        f"Company          : {company}\n"
        f"Email            : {email}\n"
        f"Phone / WhatsApp : {phone}\n"
        f"Business type    : {biz}\n"
        f"Monthly orders   : {size}\n"
        f"Received         : {received}\n"
        f"Source           : {source}\n\n"
        f"{'-' * 52}\n"
        f"What they want to see:\n\n{message}\n\n"
        f"{'=' * 52}\n"
        f"Reply to this email to reach {name} directly at {email}.\n"
        f"Phone: {phone}\n"
    )

    # Log the full lead BEFORE attempting SMTP. If the mail server is down or
    # misconfigured, the enquiry is still recoverable from the application log
    # instead of being lost between the visitor's click and a silent failure.
    logger.info(
        "LEAD RECEIVED | name=%s | company=%s | email=%s | phone=%s | type=%s | orders=%s | msg=%s",
        name, company, email, phone, biz, size, message[:300],
    )

    cfg = _smtp_config()
    if not cfg:
        logger.error(
            "send_lead_email: SMTP NOT CONFIGURED — lead from %s (%s) was NOT emailed to %s. "
            "Set SMTP_HOST, SMTP_USER and SMTP_PASSWORD in the backend .env.",
            name, email, _LEAD_EMAIL,
        )
        return False

    try:
        subject = f"[LEAD] Book a call — {name}" + (f" · {company}" if company != "—" else "")
        # Reply-To only when the address is real, so Reply never opens a dead "—".
        _send(cfg, [_LEAD_EMAIL], subject, body,
              reply_to=email if "@" in email else None)
        logger.info("send_lead_email: lead email delivered to %s for %s", _LEAD_EMAIL, email)
    except Exception as exc:
        logger.exception(
            "send_lead_email: FAILED to email lead from %s (%s) to %s: %s",
            name, email, _LEAD_EMAIL, exc,
        )
        return False

    # Acknowledge to the person who filled the form, when the address looks real.
    # A failure here must not fail the request — the team already has the lead.
    if "@" in email and "." in email.split("@")[-1]:
        try:
            _send(
                cfg,
                [email],
                "Thanks — we'll be in touch about FastOrderLogic",
                (
                    f"Hi {name},\n\n"
                    "Thanks for your interest in FastOrderLogic. Our team will reach out "
                    "shortly to set up a live walkthrough on your own catalogue.\n\n"
                    "What we'll cover:\n"
                    "  • Aria AI selling on WhatsApp in your languages\n"
                    "  • The wholesale negotiation ladder against your margins\n"
                    "  • Courier plus payment automation\n"
                    "  • Pricing for your order volume\n\n"
                    f"Store: {_STORE}\n"
                ),
            )
            logger.info("send_lead_email: acknowledgement sent to %s", email)
        except Exception as exc:
            logger.warning("send_lead_email: acknowledgement failed for %s: %s", email, exc)

    return True
