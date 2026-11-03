"""
services/invoice_whatsapp.py
────────────────────────────
Send a Zoho invoice to the open chat as the `invoice_document` template: the
invoice PDF as the header, customer / amount / invoice number in the body, and
a Call button to the office number.

The template is created on the WABA the first time it is needed (the PDF being
sent doubles as Meta's header sample). Meta reviews it before it can be used,
so that first press reports "submitted for approval" instead of sending.
"""

from __future__ import annotations

import re
from typing import Any, Dict

import requests

from services import whatsapp_templates as wt

TEMPLATE_NAME = "invoice_document"
CALL_NUMBER = "+919311886444"
# mTm/2026-27/2227 — the FY in the middle rolls over every April.
INVOICE_NO_RE = re.compile(r"\bmTm/\d{4}-\d{2}/\d+\b", re.IGNORECASE)

TEMPLATE_SPEC: Dict[str, Any] = {
    "name": TEMPLATE_NAME,
    "language": "en",
    "category": "UTILITY",
    "header": {"format": "document"},
    "body": (
        "Hello 👋, {{1}},\n"
        "Thank you for your purchase from mTm amount of ₹{{2}} for the invoice - {{3}}. "
        "You can view and Download the invoice .Thank you for choosing us .If you have "
        "any questions or need support, feel free to contact us\n"
        "- The Maseehum Task Manager Private Limited Team mTm"
    ),
    "body_samples": ["NECOLA TECHNOLOGIES", "2,17,710.00", "mTm/2026-27/2199"],
    "footer": "Please confirm receiving. Reply with Okay.",
    "buttons": [{"type": "phone_number", "text": "Call", "phone_number": CALL_NUMBER}],
}


def inr(amount: float) -> str:
    """2,17,710.00 — Indian digit grouping."""
    whole, frac = f"{float(amount):.2f}".split(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return sign + ",".join(groups + [tail]) + "." + frac


def find_invoice(invoice_number: str) -> Dict[str, Any]:
    """The Zoho invoice with exactly this number, plus its PDF bytes."""
    from routes.zoho import ZOHO_API_BASE, zoho_headers

    headers = zoho_headers()
    res = requests.get(
        f"{ZOHO_API_BASE}/invoices",
        params={"invoice_number": invoice_number},
        headers=headers,
        timeout=30,
    )
    if res.status_code != 200:
        raise wt.TemplateError(f"Zoho lookup failed ({res.status_code}).")
    # invoice_number is a contains-filter in Zoho; insist on the exact one.
    inv = next(
        (i for i in res.json().get("invoices") or []
         if str(i.get("invoice_number") or "").lower() == invoice_number.lower()),
        None,
    )
    if not inv:
        raise wt.TemplateError(f"Invoice {invoice_number} was not found in Zoho.")
    pdf = requests.get(
        f"{ZOHO_API_BASE}/invoices/{inv['invoice_id']}",
        params={"accept": "pdf"},
        headers=headers,
        timeout=60,
    )
    if pdf.status_code != 200 or not pdf.content.startswith(b"%PDF"):
        raise wt.TemplateError(f"Could not download the PDF for {invoice_number} from Zoho.")
    return {
        "invoice_number": inv["invoice_number"],
        "customer_name": inv.get("customer_name") or "",
        "total": float(inv.get("total") or 0),
        "pdf": pdf.content,
    }


def send_values(inv: Dict[str, Any], pdf_url: str, download_url: str) -> Dict[str, Any]:
    return {
        "header_media_url": pdf_url,
        "header_download_url": download_url,
        "header_filename": inv["invoice_number"].replace("/", "") + ".pdf",
        "body": [inv["customer_name"], inr(inv["total"]), inv["invoice_number"]],
    }


def caption(inv: Dict[str, Any]) -> str:
    """The template's wording as a plain PDF caption, for an open 24h window."""
    body = TEMPLATE_SPEC["body"]
    for i, v in enumerate(send_values(inv, "", "")["body"], 1):
        body = body.replace("{{%d}}" % i, v)
    return f"{body}\n\n📞 Call us: {CALL_NUMBER}\n{TEMPLATE_SPEC['footer']}"


if __name__ == "__main__":
    assert inr(217710) == "2,17,710.00"
    assert inr(999) == "999.00"
    assert inr(1234567.5) == "12,34,567.50"
    assert INVOICE_NO_RE.search("pls send mtm/2026-27/2227 thanks").group() == "mtm/2026-27/2227"
    assert INVOICE_NO_RE.search("mTm/2027-28/15")
    assert not INVOICE_NO_RE.search("mTm/26-27/15")
    comps = wt.build_create_components({**TEMPLATE_SPEC, "header": {"format": "document", "handle": "h"}})
    assert comps[0] == {"type": "HEADER", "format": "DOCUMENT", "example": {"header_handle": ["h"]}}
    assert comps[-1]["buttons"][0]["type"] == "PHONE_NUMBER"
    tpl = {"components": comps, "category": "UTILITY"}
    sent = wt.build_send_components(tpl, send_values(
        {"invoice_number": "mTm/2026-27/2199", "customer_name": "NECOLA", "total": 217710},
        "https://x/a.pdf", "https://x/a.pdf?dl=1"))
    assert sent[0]["parameters"][0]["document"] == {"link": "https://x/a.pdf", "filename": "mTm2026-272199.pdf"}
    assert [p["text"] for p in sent[1]["parameters"]] == ["NECOLA", "2,17,710.00", "mTm/2026-27/2199"]
    shown = wt.render_text(tpl, send_values(
        {"invoice_number": "mTm/2026-27/2199", "customer_name": "NECOLA", "total": 217710}, "", ""))
    assert shown.startswith("Hello 👋, NECOLA,") and "₹2,17,710.00" in shown
    assert shown.endswith("Reply with Okay.\n\n[Call]"), shown[-60:]
    cap = caption({"invoice_number": "mTm/2026-27/2199", "customer_name": "NECOLA", "total": 217710})
    assert "Hello 👋, NECOLA," in cap and "₹2,17,710.00 for the invoice - mTm/2026-27/2199" in cap
    assert "{{" not in cap and cap.endswith("Reply with Okay.")
    print("ok")
