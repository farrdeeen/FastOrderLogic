"""Bulk dispatch slip as a vector PDF: real text, a drawn CODE128 barcode.

The PDF twin of frontend/src/components/orders/bulkSlipHtml.js (the print job),
same five blocks at the same sizes: template logo · order id, courier barcode,
from address, to address, item details (A5 only). Change one, change the other.
Only the template logo is an image; everything else is drawn.
"""

import logging
import urllib.request
from io import BytesIO
from typing import Optional
from urllib.parse import urlparse

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib.colors import HexColor, black, white
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

from services.chat_media_service import MEDIA_ROOT
from services.courier_tracking import tracking_for

logger = logging.getLogger(__name__)

# Matches SIZE_CONFIG in bulkSlipHtml.js (px there → mm here at 96 dpi).
SIZES = {
    "A5": {"w": 148, "h": 210, "pad": 7, "font": 10.5, "barcode_h": 16, "logo_h": 17, "items": True},
    "A6": {"w": 105, "h": 148, "pad": 5, "font": 8.5, "barcode_h": 11, "logo_h": 11, "items": False},
}
GREY = HexColor("#555555")
LIGHT = HexColor("#999999")

# ponytail: Helvetica is Latin-only; a Devanagari consignee name prints as boxes.
# Register a Unicode TTF (DejaVu/Noto) if sheets ever carry non-Latin names.
FONT, BOLD, MONO = "Helvetica", "Helvetica-Bold", "Courier-Bold"


def _rupees(value) -> str:
    """Indian grouping, as the HTML slip shows it: 344750 → Rs. 3,44,750."""
    try:
        n = round(float(value))
    except (TypeError, ValueError):
        return "Rs. -"
    s = str(abs(n))
    head, tail = s[:-3], s[-3:]
    while len(head) > 2:
        tail = f"{head[-2:]},{tail}"
        head = head[:-2]
    return f"Rs. {'-' if n < 0 else ''}{head + ',' if head else ''}{tail}"


def load_logo(url: Optional[str]) -> Optional[ImageReader]:
    """The uploaded logo from local media storage, else over HTTP."""
    if not url:
        return None
    path = urlparse(url).path
    if path.startswith("/media/"):
        local = (MEDIA_ROOT / path[len("/media/"):]).resolve()
        if local.is_relative_to(MEDIA_ROOT.resolve()) and local.is_file():
            return ImageReader(str(local))
    if url.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return ImageReader(BytesIO(resp.read()))
        except Exception as exc:
            logger.warning("Slip logo %s unavailable: %s", url, exc)
    return None


def _barcode_value(slip: dict) -> str:
    """barcodeValueFor() in courierTheme.js: Ekart scans the WBN, others the AWB."""
    awb = slip.get("awb_number") or ""
    if not awb or awb == "To be assigned":
        return ""
    if str(slip.get("courier_partner") or "").lower() == "ekart":
        return slip.get("courier_wbn") or awb
    return awb


def draw_slip(c: canvas.Canvas, slip: dict, template: Optional[dict], size: str, logo=None) -> None:
    cfg = SIZES.get(size) or SIZES["A5"]
    W, H, pad, fs = cfg["w"] * mm, cfg["h"] * mm, cfg["pad"] * mm, cfg["font"]
    x0, x1, inner = pad, W - pad, W - 2 * pad
    y = H - pad

    def lines(text, font, size_pt, width):
        out = []
        for part in str(text or "").splitlines() or [""]:
            out += simpleSplit(part, font, size_pt, width) or [""]
        return out

    def title(label):
        nonlocal y
        c.setFont(BOLD, fs * 0.7)
        c.setFillColor(GREY)
        c.drawString(x0, y - fs * 0.7, label.upper())
        c.setFillColor(black)
        y -= fs * 0.7 + 1.5 * mm

    def box(rows, border, fill, line_w):
        """rows = [(font, size, text)], wrapped inside a bordered box."""
        nonlocal y
        wrapped = [(f, s, ln) for f, s, t in rows for ln in lines(t, f, s, inner - 4 * mm)]
        height = sum(s * 1.5 for _, s, _ in wrapped) + 2 * mm
        c.setStrokeColor(border)
        c.setFillColor(fill)
        c.setLineWidth(line_w)
        c.roundRect(x0, y - height, inner, height, 1 * mm, stroke=1, fill=1)
        c.setFillColor(black)
        ty = y - 1 * mm
        for f, s, ln in wrapped:
            ty -= s * 1.5
            c.setFont(f, s)
            c.drawString(x0 + 2 * mm, ty + s * 0.35, ln)
        y -= height + 3 * mm

    # Header: logo left, order id right, rule under.
    logo_h = cfg["logo_h"] * mm
    if logo is not None:
        iw, ih = logo.getSize()
        scale = min(logo_h / ih, 45 * mm / iw)
        c.drawImage(logo, x0, y - ih * scale, iw * scale, ih * scale, mask="auto")
    else:
        c.setFont(FONT, fs * 0.8)
        c.setFillColor(LIGHT)
        c.drawString(x0, y - logo_h / 2, (template or {}).get("name") or "No logo")
        c.setFillColor(black)
    c.setFont(MONO, fs * 1.3)
    c.drawRightString(x1, y - logo_h / 2 - fs * 0.4, str(slip.get("order_id") or ""))
    y -= logo_h + 3 * mm
    c.setLineWidth(2 * 0.75)
    c.line(x0, y, x1, y)
    y -= 3 * mm

    # Barcode box.
    value = _barcode_value(slip)
    sub = []
    if value:
        track = tracking_for(slip)
        sub.append(f"{track['label']} — CODE128")
        if track["courier"] == "ekart" and slip.get("awb_number") != value:
            sub.append(f"Tracking ID: {slip['awb_number']}")
        bar = Code128(value, barHeight=cfg["barcode_h"] * mm, barWidth=0.55 * mm, quiet=False)
        if bar.width > inner - 6 * mm:
            bar = Code128(value, barHeight=cfg["barcode_h"] * mm,
                          barWidth=0.55 * mm * (inner - 6 * mm) / bar.width, quiet=False)
        height = bar.height + fs * 1.6 + len(sub) * fs * 0.9 + 4 * mm
    else:
        height = 12 * mm
    c.setLineWidth(1.5 * 0.75)
    c.roundRect(x0, y - height, inner, height, 1.2 * mm)
    if value:
        by = y - 2 * mm - bar.height
        bar.drawOn(c, x0 + (inner - bar.width) / 2, by)
        c.setFont(MONO, fs * 1.05)
        ty = by - fs * 1.2
        c.drawCentredString(W / 2, ty, value)
        c.setFont(FONT, fs * 0.62)
        c.setFillColor(HexColor("#777777"))
        for s in sub:
            ty -= fs * 0.9
            c.drawCentredString(W / 2, ty, s)
        c.setFillColor(black)
    else:
        c.setFont(FONT, fs * 0.72)
        c.setFillColor(HexColor("#bbbbbb"))
        c.drawCentredString(W / 2, y - height / 2 - fs * 0.25, "STICK COURIER BARCODE / LABEL HERE")
        c.setFillColor(black)
    y -= height + 3 * mm

    title("From")
    box([(FONT, fs * 0.85, (template or {}).get("warehouse_address") or "—")],
        HexColor("#888888"), HexColor("#f5f5f5"), 0.75)

    a = slip.get("address") or {}
    to = [(BOLD, fs * 1.1, a.get("name") or "")]
    to.append((FONT, fs, ", ".join(p for p in (a.get("address_line"), a.get("locality")) if p)))
    to.append((FONT, fs, f"{a.get('city') or ''}, {a.get('state_name') or ''} — {a.get('pincode') or ''}"))
    if a.get("landmark"):
        to.append((FONT, fs, f"Near: {a['landmark']}"))
    to.append((BOLD, fs, f"Ph: {a.get('mobile') or ''}"))
    title("To")
    box(to, black, HexColor("#f9f9f9"), 1.5 * 0.75)

    if not cfg["items"]:
        return
    items = slip.get("items") or []
    title("Item Details")
    ts = fs * 0.83
    row_h = ts * 1.5
    col_qty = 14 * mm
    col_no = 7 * mm
    name_w = inner - col_no - col_qty - 2 * mm
    c.setFillColor(HexColor("#111111"))
    c.rect(x0, y - row_h, inner, row_h, stroke=0, fill=1)
    c.setFillColor(white)
    c.setFont(BOLD, ts * 0.95)
    for label, x in (("#", x0 + 1 * mm), ("Product", x0 + col_no), ("Qty", x1 - col_qty / 2)):
        (c.drawCentredString if label == "Qty" else c.drawString)(x, y - row_h + ts * 0.45, label)
    c.setFillColor(black)
    y -= row_h

    footer = row_h + fs * 2.5  # total-qty row + amount line
    c.setLineWidth(0.5)
    c.setStrokeColor(HexColor("#dddddd"))
    for i, it in enumerate(items, start=1):
        name_lines = lines(it.get("product_name"), FONT, ts, name_w)
        h = len(name_lines) * row_h
        if y - h < pad + footer:
            c.setFont(FONT, ts)
            c.drawString(x0 + col_no, y - row_h + ts * 0.45, f"+ {len(items) - i + 1} more item(s)")
            y -= row_h
            break
        c.setFont(FONT, ts)
        c.drawString(x0 + 1 * mm, y - row_h + ts * 0.45, str(i))
        for j, ln in enumerate(name_lines):
            c.drawString(x0 + col_no, y - (j + 1) * row_h + ts * 0.45, ln)
        c.drawCentredString(x1 - col_qty / 2, y - row_h + ts * 0.45, str(it.get("quantity") or ""))
        y -= h
        c.line(x0, y, x1, y)

    total_qty = sum(int(it.get("quantity") or 0) for it in items)
    c.setStrokeColor(black)
    c.setLineWidth(1.5)
    c.line(x0, y, x1, y)
    c.setFont(BOLD, ts)
    c.drawString(x0 + 1 * mm, y - row_h + ts * 0.45, "Total qty")
    c.drawCentredString(x1 - col_qty / 2, y - row_h + ts * 0.45, str(total_qty))
    y -= row_h + 2 * mm

    line_sum = sum(float(it.get("total_price") or 0) for it in items)
    total = float(slip.get("total_amount") or 0) or line_sum
    c.setFont(BOLD, fs * 1.05)
    c.drawRightString(x1, y - fs, f"Total Amount: {_rupees(total)}")


def slip_pdf(slip: dict, template: Optional[dict], size: str = "A5", logo=None) -> bytes:
    cfg = SIZES.get(size) or SIZES["A5"]
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(cfg["w"] * mm, cfg["h"] * mm))
    c.setTitle(f"Dispatch slip {slip.get('order_id') or ''}")
    if logo is None and template:
        logo = load_logo(template.get("logo_url"))
    draw_slip(c, slip, template, size, logo)
    c.showPage()
    c.save()
    return buf.getvalue()


if __name__ == "__main__":
    assert _rupees(344750) == "Rs. 3,44,750"
    assert _rupees(950) == "Rs. 950"
    assert _rupees(12345678) == "Rs. 1,23,45,678"
    pdf = slip_pdf(
        {"order_id": "06209#08793", "awb_number": "12975410146230", "courier_partner": "delhivery",
         "total_amount": 34475, "address": {"name": "Test", "city": "Agra", "pincode": "282001"},
         "items": [{"product_name": "Scanner", "quantity": 2, "total_price": 0}]},
        {"name": "T", "warehouse_address": "Line 1\nLine 2"},
    )
    assert pdf.startswith(b"%PDF") and b"/XObject" not in pdf  # no images without a logo
    print("ok", len(pdf))
