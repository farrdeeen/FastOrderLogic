"""
services/quotation_pdf.py
─────────────────────────
Corporate quotation PDF in the mTm brand (logo green; orange only for rules).

Page 1: logo header, client + quotation-details boxes, the price summary grouped
by store category, then terms (typed notes + the shipping line) and the signed
signatory. Then one page per item: photo, chosen options, price card, what the
set includes, specifications.

An item may bundle add-ons ("GPS + DaSh antenna"): it prints as ONE line priced
device + add-ons. To offer alternatives, add the device twice with different
add-ons. There is deliberately no subtotal or grand total — the customer may
take only some of the lines.

Shipping & packaging (quote["shipping"]) is a sentence in the terms, never a
table column: mode "single" (one charge, one address), "per_set" (charge per
set, separate addresses), or blank (left out entirely).

render_quotation(quote) is a pure function of the payload the Quotation tab
sends — prices included — so an edited price prints exactly as typed and a
saved quotation re-renders identically. Only the photos are fetched.

Rupee amounts print as "Rs." — the built-in PDF fonts have no ₹ glyph.
"""

import io
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from typing import Optional
from xml.sax.saxutils import escape

import requests
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate, Frame, Image, KeepTogether, NextPageTemplate, PageBreak, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

logger = logging.getLogger(__name__)

LOGO_PATH = os.path.join(os.path.dirname(__file__), "..", "assets", "mtm_logo.png")
SIGNATURE_PATH = os.path.join(os.path.dirname(__file__), "..", "assets", "authorised_signature.png")

COMPANY = {
    "name": "Maseehum Task Manager Private Limited",
    "address": "722B, 7th Floor, Hemkunt Chambers, Nehru Place, South Delhi, Delhi 110019, India",
    "gstin": "07AAOCM9338C1Z7",
    "msme": "UDYAM-DL-08-0021718",
    "phone": "+91 11 4718 6444",
    "whatsapp": "+91 93118 86444",
    "email": "sales@mtm-store.com",
    "web": "www.mtm-store.com",
}

# Printed in this order, each only when filled in — a blank never leaves a gap.
CLIENT_FIELDS = [
    ("name", None), ("contact_person", "Attn"), ("address", None),
    ("phone", "Phone"), ("email", "Email"), ("gstin", "GSTIN"),
]

# Brand, sampled from the logo.
GREEN = colors.HexColor("#155300")
GREEN_SOFT = colors.HexColor("#EEF4EA")
GREEN_ZEBRA = colors.HexColor("#F7FAF5")
ORANGE = colors.HexColor("#FD8C02")  # rules and bars only, never text
INK = colors.HexColor("#1F2A1F")
MUTED = colors.HexColor("#5F6B5F")
RULE = colors.HexColor("#D5DED0")

PAGE_W, PAGE_H = A4
MARGIN = 14 * mm
CONTENT_W = PAGE_W - 2 * MARGIN


def _style(name, **kw):
    base = {"fontName": "Helvetica", "fontSize": 9.2, "leading": 12.6, "textColor": INK}
    base.update(kw)
    return ParagraphStyle(name, **base)


S = {
    "body": _style("body"),
    "just": _style("just", alignment=TA_JUSTIFY),
    "bold": _style("bold", fontName="Helvetica-Bold"),
    "small": _style("small", fontSize=7.8, leading=10.4, textColor=MUTED),
    "smalljust": _style("smalljust", fontSize=8.2, leading=11, textColor=MUTED, alignment=TA_JUSTIFY),
    "co": _style("co", fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=GREEN),
    "doc": _style("doc", fontName="Helvetica-Bold", fontSize=21, leading=24, textColor=GREEN, alignment=TA_RIGHT),
    "label": _style("label", fontName="Helvetica-Bold", fontSize=7.4, leading=9.5, textColor=GREEN),
    "labelw": _style("labelw", fontName="Helvetica-Bold", fontSize=7.4, leading=9.5,
                     textColor=colors.HexColor("#CFE3C5")),
    "h2": _style("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=14, textColor=GREEN),
    "th": _style("th", fontName="Helvetica-Bold", fontSize=8.2, leading=10.5, textColor=colors.white),
    "thr": _style("thr", fontName="Helvetica-Bold", fontSize=8.2, leading=10.5, textColor=colors.white,
                  alignment=TA_RIGHT),
    "num": _style("num", alignment=TA_RIGHT),
    "numb": _style("numb", fontName="Helvetica-Bold", alignment=TA_RIGHT),
    "big": _style("big", fontName="Helvetica-Bold", fontSize=15, leading=18, textColor=GREEN),
    "white": _style("white", fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=colors.white),
    "whiter": _style("whiter", fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=colors.white,
                     alignment=TA_RIGHT),
    "cat": _style("cat", fontName="Helvetica-Bold", fontSize=7.8, leading=10, textColor=GREEN),
    "psub": _style("psub", fontSize=9.5, leading=12.5, textColor=colors.HexColor("#CFE3C5")),
    "ptitle": _style("ptitle", fontName="Helvetica-Bold", fontSize=13.5, leading=17, textColor=colors.white),
    "words": _style("words", fontName="Helvetica-Oblique", fontSize=8.8, leading=12, textColor=MUTED,
                    alignment=TA_RIGHT),
}


# ─── Money ───────────────────────────────────────────────────────────────────
def money(v) -> str:
    return f"Rs. {float(v or 0):,.2f}"


def _n(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _q(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def set_price(item: dict) -> float:
    """Price of one set: the product plus every add-on bundled into this line."""
    return _n(item.get("unit_price")) + sum(_n(a.get("unit_price")) for a in item.get("addons") or [])


def shipping_text(quote: dict) -> str:
    """The shipping & packaging sentence for the terms, or '' when it was left blank."""
    s = quote.get("shipping") or {}
    mode, method = s.get("mode"), str(s.get("method") or "").strip()
    via = f" via {method}" if method else ""
    if mode == "single":
        return f"Shipping & Packaging: {money(s.get('charge'))} in total, for delivery to a single address{via}."
    if mode == "per_set":
        return f"Shipping & Packaging: {money(s.get('charge'))} per set, for delivery of each set to a separate address{via}."
    return ""


def shipping_short(quote: dict) -> str:
    s = quote.get("shipping") or {}
    if s.get("mode") == "single":
        return f"{money(s.get('charge'))}, single address"
    if s.get("mode") == "per_set":
        return f"{money(s.get('charge'))} per set, multiple addresses"
    return ""


def grouped_items(quote: dict) -> list:
    """[(category, [(n, item), …]), …] — categories in order of first appearance, items numbered in that order."""
    groups: dict = {}
    for item in quote.get("items") or []:
        groups.setdefault(str(item.get("category") or "").strip() or "Other", []).append(item)
    out, n = [], 0
    for cat, items in groups.items():
        rows = []
        for item in items:
            n += 1
            rows.append((n, item))
        out.append((cat, rows))
    return out



# ─── Helpers ─────────────────────────────────────────────────────────────────
def heading(quote: dict) -> str:
    """The document's title — 'Quotation' unless the user typed another (e.g. 'Price List')."""
    return " ".join(str(quote.get("heading") or "").split()) or "Quotation"


def _p(text, style="body") -> Paragraph:
    return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), S[style])


def client_lines(client: Optional[dict]) -> list:
    """(label, value) for every client field that has a value, nothing else."""
    out = []
    for key, label in CLIENT_FIELDS:
        value = str((client or {}).get(key) or "").strip()
        if value:
            out.append((label, value))
    return out


@lru_cache(maxsize=256)
def _fetch(url: str) -> Optional[bytes]:
    # ponytail: per-process cache of photo bytes, never expires — fine for a few
    # hundred product photos; a re-uploaded photo shows after a restart.
    try:
        r = requests.get(url, timeout=10)
        r.raise_for_status()
        img = PILImage.open(io.BytesIO(r.content))  # raises on formats PIL can't read (AVIF)
        img.thumbnail((900, 900))
        if img.mode != "RGB":  # flatten transparency onto white — JPEG has no alpha
            img = img.convert("RGBA")
            flat = PILImage.new("RGB", img.size, "white")
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue()
    except Exception as exc:
        logger.warning("quotation: image %s unusable: %s", url, exc)
        return None


def _image(data: Optional[bytes], max_w: float, max_h: float):
    if not data:
        return None
    w, h = ImageReader(io.BytesIO(data)).getSize()
    scale = min(max_w / w, max_h / h)
    return Image(io.BytesIO(data), width=w * scale, height=h * scale)


def _photo(url: str, max_w: float, max_h: float):
    return _image(_fetch(url) if url else None, max_w, max_h)


def _asset(path: str, size: float):
    try:
        with open(path, "rb") as f:
            return _image(f.read(), size, size)
    except OSError:
        return None


def _logo(size: float):
    return _asset(LOGO_PATH, size)


def _boxed(content, width, height=None, bg=colors.white, border=RULE, pad=6):
    t = Table([[content]], colWidths=[width], rowHeights=[height] if height else None)
    t.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, border), ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
        ("LEFTPADDING", (0, 0), (-1, -1), pad), ("RIGHTPADDING", (0, 0), (-1, -1), pad),
    ]))
    return t


def _section(title: str) -> list:
    """Green heading with a short orange underline."""
    bar = Table([[""]], colWidths=[18 * mm], rowHeights=[1.6])
    bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ORANGE)]))
    bar.hAlign = "LEFT"
    return [Spacer(1, 9), _p(title, "h2"), Spacer(1, 2.5), bar, Spacer(1, 6)]


def _variant_text(item: dict) -> str:
    return "  ·  ".join(
        f"{v.get('name')}: {v.get('option')}" for v in item.get("variants") or [] if v.get("option")
    )


def _addon_text(item: dict) -> str:
    names = [str(a.get("name") or "").strip() for a in item.get("addons") or []]
    return "With " + ", ".join(n for n in names if n) if any(names) else ""


# ─── Page 1 ──────────────────────────────────────────────────────────────────
def _header(quote: dict) -> list:
    co = [
        _p(COMPANY["name"], "co"), Spacer(1, 2),
        _p(COMPANY["address"], "small"),
        _p(f"GSTIN: {COMPANY['gstin']}   |   MSME: {COMPANY['msme']}", "small"),
        _p(f"Phone: {COMPANY['phone']}   |   WhatsApp: {COMPANY['whatsapp']}", "small"),
        _p(f"{COMPANY['email']}   |   {COMPANY['web']}", "small"),
    ]
    meta_rows = [["Date", quote.get("date") or date.today().strftime("%d %b %Y")]]
    if quote.get("ref"):
        meta_rows.append(["Ref. No.", quote["ref"]])
    if quote.get("valid_until"):
        meta_rows.append(["Valid until", quote["valid_until"]])
    meta = Table([[_p(k, "small"), _p(v, "numb")] for k, v in meta_rows], colWidths=[20 * mm, 32 * mm])
    meta.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    meta.hAlign = "RIGHT"
    title = heading(quote).upper()
    # Long headings ("PROFORMA INVOICE") step down a size instead of wrapping.
    doc_style = S["doc"] if len(title) <= 10 else ParagraphStyle("docs", parent=S["doc"], fontSize=15, leading=18)
    right = [Paragraph(escape(title), doc_style), Spacer(1, 6), meta]

    logo = _logo(23 * mm) or ""
    t = Table([[logo, co, right]], colWidths=[27 * mm, CONTENT_W - 27 * mm - 54 * mm, 54 * mm])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    band = Table([["", ""]], colWidths=[CONTENT_W * 0.78, CONTENT_W * 0.22], rowHeights=[2.4])
    band.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), GREEN), ("BACKGROUND", (1, 0), (1, 0), ORANGE)]))
    return [t, band, Spacer(1, 8)]


def _info_boxes(quote: dict) -> list:
    """'Quotation for' (only with client details) beside the quotation details box."""
    details = [_p(f"{heading(quote).upper()} DETAILS", "label"), Spacer(1, 4)]
    if str(quote.get("subject") or "").strip():
        details.append(Paragraph(f"<b>Subject:</b> {escape(quote['subject'].strip())}", S["body"]))
    details.append(Paragraph(f"<b>Items:</b> {len(quote.get('items') or [])}", S["body"]))
    if shipping_short(quote):
        details.append(Paragraph(f"<b>Shipping &amp; Packaging:</b> {escape(shipping_short(quote))}", S["body"]))

    lines = client_lines(quote.get("client"))
    if lines:
        client = [_p("PREPARED FOR", "label"), Spacer(1, 4)]
        for i, (label, value) in enumerate(lines):
            client.append(_p(value, "bold") if i == 0 and label is None
                          else _p(value if label is None else f"{label}: {value}"))
        cells, widths = [[client, details]], [CONTENT_W * 0.56, CONTENT_W * 0.44]
    else:
        cells, widths = [[details]], [CONTENT_W]

    t = Table(cells, colWidths=widths)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, -1), GREEN_SOFT),
        ("LINEBEFORE", (0, 0), (0, 0), 2.4, GREEN),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
    ]
    if lines:
        style.append(("LINEBEFORE", (1, 0), (1, 0), 0.6, RULE))
    t.setStyle(TableStyle(style))
    return [t]


def _summary(quote: dict) -> list:
    """Items grouped under their store category. No subtotal or grand total by
    design: the customer may pick only some lines (e.g. one of two GPS bundles)."""
    head = ["#", "", "Description", "Qty", "Unit Price", "Amount"]
    rows = [[_p(h, "thr" if i >= 3 else "th") for i, h in enumerate(head)]]
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), GREEN),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, RULE),
        ("LINEBELOW", (0, -1), (-1, -1), 0.9, GREEN),
    ]
    for cat, items in grouped_items(quote):
        rows.append([_p(cat.upper(), "cat"), "", "", "", "", ""])
        r = len(rows) - 1
        style += [("SPAN", (0, r), (-1, r)), ("BACKGROUND", (0, r), (-1, r), GREEN_SOFT),
                  ("TOPPADDING", (0, r), (-1, r), 2), ("BOTTOMPADDING", (0, r), (-1, r), 2)]
        for n, item in items:
            desc = [_p(item.get("name"), "bold")]
            for extra in (_addon_text(item), _variant_text(item)):
                if extra:
                    desc.append(_p(extra, "small"))
            qty, price = _q(item.get("qty")), set_price(item)
            rows.append([_p(str(n)), _photo(item.get("image_url"), 10.5 * mm, 10.5 * mm) or "", desc,
                         _p(str(qty), "num"), _p(money(price), "num"), _p(money(qty * price), "numb")])

    widths = [7 * mm, 15 * mm, 0, 11 * mm, 26 * mm, 27 * mm]
    widths[2] = CONTENT_W - sum(widths)
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle(style))
    return [t]


def _closing(quote: dict) -> list:
    """Terms (the typed notes + the shipping line) and the signatory, kept together on page 1."""
    terms = [l.strip() for l in (quote.get("notes") or "").splitlines() if l.strip()]
    if shipping_text(quote):
        terms.append(shipping_text(quote))
    sign_w = 64 * mm
    left = []
    if terms:
        left += _section("Terms & Conditions")
        left += [Paragraph(f"{n}.&nbsp;&nbsp;{escape(t)}", S["just"]) for n, t in enumerate(terms, 1)]
    sign = [_p(f"For {COMPANY['name']}", "bold"), Spacer(1, 3),
            _asset(SIGNATURE_PATH, 21 * mm) or Spacer(1, 21), Spacer(1, 2),
            Table([[""]], colWidths=[sign_w - 4 * mm], rowHeights=[0.1],
                  style=[("LINEABOVE", (0, 0), (-1, -1), 0.6, MUTED)]),
            _p("Authorised Signatory", "small")]
    # Terms beside the signatory (not above it) so both stay on page 1.
    t = Table([[left, "", sign]], colWidths=[CONTENT_W - sign_w - 6 * mm, 6 * mm, sign_w])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    out = [Spacer(1, 4), t]
    return [KeepTogether(out)]


# ─── Product pages ───────────────────────────────────────────────────────────
def _product_page(n: int, total: int, item: dict) -> list:
    head = [_p(f"ITEM {n} OF {total}" + (f"  ·  {str(item.get('category')).upper()}" if item.get("category") else ""),
               "labelw"), Spacer(1, 2), _p(item.get("name"), "ptitle")]
    if _addon_text(item):
        head.append(_p(_addon_text(item), "psub"))
    title = Table([[head]], colWidths=[CONTENT_W])
    title.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), GREEN), ("LINEBELOW", (0, 0), (-1, -1), 2.4, ORANGE),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
    ]))
    out = [title, Spacer(1, 10)]

    photo_w = 72 * mm
    photo = _boxed(_photo(item.get("image_url"), photo_w - 12, photo_w - 12) or _p("Image not available", "small"),
                   photo_w, photo_w)

    right_w = CONTENT_W - photo_w - 8 * mm
    facts = []
    if (item.get("description") or "").strip():
        facts += [_p(item["description"].strip(), "just"), Spacer(1, 8)]
    opts = [(v.get("name"), v.get("option")) for v in item.get("variants") or [] if v.get("option")]
    if opts:
        ot = Table([[_p(k, "small"), _p(v, "bold")] for k, v in opts], colWidths=[right_w * 0.42, right_w * 0.58])
        ot.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        facts += [_p("SELECTED OPTIONS", "label"), Spacer(1, 2), ot, Spacer(1, 8)]

    # Price card: with add-ons it shows how the set price is made up.
    addons = item.get("addons") or []
    qty, price = _q(item.get("qty")), set_price(item)
    card = []
    if addons:
        card.append([_p("Device"), _p(money(item.get("unit_price")), "num")])
        card += [[_p(f"+ {a.get('name')}"), _p(money(a.get("unit_price")), "num")] for a in addons]
        card.append([_p("Price per set", "bold"), _p(money(price), "numb")])
    else:
        card.append([_p("Unit price"), _p(money(price), "num")])
    card.append([_p("Quantity"), _p(str(qty), "num")])
    card.append([_p("Amount", "white"), _p(money(qty * price), "whiter")])
    ct = Table(card, colWidths=[right_w * 0.62, right_w * 0.38])
    ct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -2), GREEN_SOFT), ("BACKGROUND", (0, -1), (-1, -1), GREEN),
        ("LINEBELOW", (0, 0), (-1, -3), 0.4, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    facts.append(ct)

    top = Table([[photo, "", facts]], colWidths=[photo_w, 8 * mm, right_w])
    top.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    out.append(top)

    if addons:
        out += _section("Included in this Set")
        rows = [[_photo(item.get("image_url"), 15 * mm, 15 * mm) or "", _p(item.get("name"), "bold"),
                 _p("Device", "small"), _p(money(item.get("unit_price")), "num")]]
        rows += [[_photo(a.get("image_url"), 15 * mm, 15 * mm) or "", _p(a.get("name"), "bold"),
                  _p("Add-on", "small"), _p(money(a.get("unit_price")), "num")] for a in addons]
        t = Table(rows, colWidths=[20 * mm, CONTENT_W - 20 * mm - 50 * mm, 20 * mm, 30 * mm])
        style = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
                 ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                 ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        for r in range(1, len(rows), 2):
            style.append(("BACKGROUND", (0, r), (-1, r), GREEN_ZEBRA))
        t.setStyle(TableStyle(style))
        out.append(t)

    specs = [s for s in item.get("specs") or [] if len(s) == 2 and (s[0] or s[1])]
    if specs:
        out += _section("Specifications")
        t = Table([[_p(k, "bold"), _p(v, "just")] for k, v in specs], colWidths=[58 * mm, CONTENT_W - 58 * mm])
        style = [
            ("BACKGROUND", (0, 0), (0, -1), GREEN_SOFT), ("BOX", (0, 0), (-1, -1), 0.6, RULE),
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        for r in range(1, len(specs), 2):
            style.append(("BACKGROUND", (1, r), (1, r), GREEN_ZEBRA))
        t.setStyle(TableStyle(style))
        out.append(t)
    return out



# ─── Page furniture ──────────────────────────────────────────────────────────
class _NumberedCanvas(rl_canvas.Canvas):
    """Defers page output so every footer can say 'Page X of Y'."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(MUTED)
            self.drawRightString(PAGE_W - MARGIN, 9 * mm, f"Page {self._pageNumber} of {total}")
            super().showPage()
        super().save()


def _footer(c, doc):
    c.saveState()
    c.setStrokeColor(GREEN)
    c.setLineWidth(0.8)
    c.line(MARGIN, 13 * mm, PAGE_W - MARGIN, 13 * mm)
    c.setFont("Helvetica", 7.5)
    c.setFillColor(MUTED)
    c.drawString(MARGIN, 9 * mm, f"{COMPANY['name']}  ·  {COMPANY['email']}  ·  {COMPANY['web']}")
    c.restoreState()


def _later_header(quote: dict):
    label = " · ".join(x for x in (heading(quote), quote.get("subject"), quote.get("ref")) if x)

    def draw(c, doc):
        c.saveState()
        top = PAGE_H - 10 * mm
        try:
            c.drawImage(LOGO_PATH, MARGIN, top - 9 * mm, 9 * mm, 9 * mm, mask="auto")
        except Exception:
            pass
        c.setFont("Helvetica-Bold", 9.5)
        c.setFillColor(GREEN)
        c.drawString(MARGIN + 11 * mm, top - 5.6 * mm, COMPANY["name"])
        c.setFont("Helvetica", 8)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - MARGIN, top - 5.6 * mm, label)
        c.setStrokeColor(ORANGE)
        c.setLineWidth(1.2)
        c.line(MARGIN, top - 11 * mm, PAGE_W - MARGIN, top - 11 * mm)
        c.restoreState()
        _footer(c, doc)

    return draw


def render_quotation(quote: dict) -> bytes:
    items = quote.get("items") or []
    urls = {i.get("image_url") for i in items} | {a.get("image_url") for i in items for a in i.get("addons") or []}
    with ThreadPoolExecutor(8) as pool:  # warm the cache in parallel; drawing then hits it
        list(pool.map(_fetch, [u for u in urls if u]))

    subject = str(quote.get("subject") or "").strip()
    story = _header(quote) + _info_boxes(quote)
    story += _section(subject or "Price Summary")
    story += _summary(quote) + _closing(quote)
    for n, item in enumerate(items, 1):
        story += [NextPageTemplate("later"), PageBreak()] + _product_page(n, len(items), item)

    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                          title=str(quote.get("subject") or "").strip() or heading(quote), author=COMPANY["name"])
    first = Frame(MARGIN, 17 * mm, CONTENT_W, PAGE_H - 17 * mm - 12 * mm, id="first", showBoundary=0,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    later = Frame(MARGIN, 17 * mm, CONTENT_W, PAGE_H - 17 * mm - 26 * mm, id="later", showBoundary=0,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([
        PageTemplate(id="first", frames=[first], onPage=_footer),
        PageTemplate(id="later", frames=[later], onPage=_later_header(quote)),
    ])
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buf.getvalue()
