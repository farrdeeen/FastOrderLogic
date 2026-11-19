"""
services/vision_service.py
──────────────────────────
One vision call, one structured answer: "what is in this photo, and what does it
mean for this conversation?"

Why this module exists
──────────────────────
Customers on WhatsApp send pictures constantly — a payment screenshot, a photo of
the device they want, a shot of the damaged item they received, a handwritten
address, a screenshot of a competitor's price. Before this module the bot could
only answer ONE question about an image ("is this a payment screenshot?") and
replied to everything else with "I can't see images, please type it" — a dead end
on the highest-intent messages in the chat.

`understand_image()` replaces that yes/no with a small structured reading of the
picture, which the normal text pipeline can then act on: the description becomes
the customer's turn, so product search, the brain, the wholesale branch and order
collection all work on a photo exactly as they do on a typed message.

Design notes
────────────
• ONE call per image. The old flow ran a separate classifier for payment proofs;
  `kind == "payment_proof"` is now a field of the same answer, so a photo never
  costs two vision calls. `detect_payment_screenshot()` stays as a thin wrapper
  so existing callers keep working.

• The bytes are sent as a data: URL when we have them. The public URL
  (https://mtmdash.com/media/...) works too, but it makes every image reading
  depend on the VM being reachable from OpenRouter's side. We already hold the
  bytes in handle_inbound_media — use them.

• The prompt is a Brain-Map block (`sys_vision`), like every other helper-LLM
  prompt here: the default lives in code, the admin can retune what the model
  looks for without a deploy. See services/core_rules.py.

• Never raises. An unreadable image degrades to kind="other" with an empty
  description, and the caller falls back to asking the customer to type — the
  behaviour that existed before this module.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from typing import Optional

import httpx

from services.ai_service import reasoning_off

logger = logging.getLogger(__name__)

_OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY", "")
_OPENROUTER_ENABLED = os.getenv("OPENROUTER_ENABLED", "true").lower() == "true"
_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Vision runs on its own model setting so the store can move image reading to a
# stronger model without touching the chat model (and vice versa). Defaults to
# whatever the chat already uses — gpt-6-luna reads images (checked).
_VISION_MODEL = os.getenv("OPENROUTER_VISION_MODEL") or os.getenv("OPENROUTER_MODEL", "openai/gpt-6-luna")

# Anything bigger than this is skipped rather than posted — a 20 MB photo would
# stall the reply for the whole burst. WhatsApp images are ~100 KB–2 MB.
_MAX_IMAGE_BYTES = int(os.getenv("VISION_MAX_IMAGE_BYTES", str(6 * 1024 * 1024)))

# What the reading may say the picture IS. Anything the model invents outside this
# set collapses to "other", which routes to the ordinary AI reply.
KIND_PAYMENT = "payment_proof"
KIND_PRODUCT = "product_photo"
KIND_DAMAGE = "damaged_item"
KIND_DOCUMENT = "document"
KIND_SCREENSHOT = "screenshot"
KIND_OTHER = "other"

_KINDS = (KIND_PAYMENT, KIND_PRODUCT, KIND_DAMAGE, KIND_DOCUMENT, KIND_SCREENSHOT, KIND_OTHER)

_VISION_SYSTEM = (
    "You are the eyes of a WhatsApp sales assistant for an Indian electronics store "
    "(biometric scanners, GPS devices, printers, cash-counting machines and similar). "
    "A customer just sent this picture. Describe what it actually shows — do not guess "
    "what they want, do not greet them, do not write a reply to them.\n\n"
    "Answer with ONLY a JSON object with these keys:\n"
    '  "kind": one of "payment_proof", "product_photo", "damaged_item", "document", '
    '"screenshot", "other".\n'
    '     payment_proof  = a UPI/bank/card screenshot showing an amount paid, a UTR or '
    "transaction reference, or 'payment successful/sent'.\n"
    '     product_photo  = a photo or screenshot OF A PRODUCT the customer is asking about '
    "(our product, a competitor's listing, a catalogue page, a device on their desk).\n"
    '     damaged_item   = a product that is broken, damaged, wrong, or a delivery problem.\n'
    '     document       = an invoice, GST certificate, visiting card, handwritten address, '
    "ID or form.\n"
    '     screenshot     = a screenshot of a chat, an order page or a tracking page.\n'
    '     other          = anything else (person, selfie, meme, blurry, unreadable).\n'
    '  "description": ONE short factual sentence describing the image, in English.\n'
    '  "text_seen": any text visible in the image, copied verbatim (empty string if none). '
    "Keep it under 400 characters.\n"
    '  "product_query": if a specific product/model is visible or named, the words to search '
    'our catalogue with (e.g. "Mantra MFS110 fingerprint scanner"). Empty string otherwise.\n'
    '  "amount": for a payment proof, just the number paid (e.g. "2499"). Empty otherwise.\n'
    '  "reference": for a payment proof, the UTR / transaction / reference number. Empty otherwise.\n'
    '  "readable": true if you could actually make out the image, false if it is too blurry, '
    "dark or cropped to tell.\n\n"
    "Report only what is really visible. If you cannot read a number, leave it empty — never "
    "invent an amount, a reference or a model number."
)


def _block(block_id: str, fallback: str) -> str:
    """The admin's version of a prompt, with the code constant as the safety net.
    Same contract as ai_service._block — an unreachable brain must never leave a
    helper LLM with no instructions."""
    try:
        from services import core_rules
        return core_rules.text_for(block_id) or fallback
    except Exception as exc:
        logger.warning("vision_service: block %s unavailable (%s) — using default", block_id, exc)
        return fallback


def _empty_reading(reason: str = "") -> dict:
    return {
        "kind": KIND_OTHER, "description": "", "text_seen": "", "product_query": "",
        "amount": "", "reference": "", "readable": False, "error": reason,
    }


def _image_payload(image_url: str, image_bytes: Optional[bytes], mime: str) -> str:
    """The value for OpenRouter's image_url field: a data: URL when we hold the
    bytes (no dependency on our media host being reachable from outside), else the
    public URL we saved the file at."""
    if image_bytes and len(image_bytes) <= _MAX_IMAGE_BYTES:
        content_type = (mime or "image/jpeg").split(";")[0].strip() or "image/jpeg"
        if not content_type.startswith("image/"):
            content_type = "image/jpeg"
        return f"data:{content_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    if image_bytes:
        logger.info("vision: image is %s bytes (> %s) — sending the URL instead",
                    len(image_bytes), _MAX_IMAGE_BYTES)
    return image_url


async def understand_image(
    image_url: str = "",
    image_bytes: Optional[bytes] = None,
    mime: str = "",
    caption: str = "",
) -> dict:
    """Read one customer image. Returns the dict shape described in _VISION_SYSTEM
    (plus "error" when the reading failed). Never raises."""
    if not (_OPENROUTER_ENABLED and _OPENROUTER_KEY):
        return _empty_reading("openrouter_disabled")
    if not (image_bytes or image_url):
        return _empty_reading("no_image")

    payload_url = _image_payload(image_url, image_bytes, mime)
    user_content = [
        {"type": "text",
         "text": (f"The customer sent this image with the caption: \"{caption[:300]}\"."
                  if (caption or "").strip() else "The customer sent this image with no caption.")},
        {"type": "image_url", "image_url": {"url": payload_url}},
    ]

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                _OPENROUTER_URL,
                json={
                    "model": _VISION_MODEL,
                    **reasoning_off(_VISION_MODEL),
                    "messages": [
                        {"role": "system", "content": _block("sys_vision", _VISION_SYSTEM)},
                        {"role": "user", "content": user_content},
                    ],
                    "max_tokens": 320,
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                },
                headers={
                    "Authorization": f"Bearer {_OPENROUTER_KEY}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://mtm-store.com",
                    "X-Title": "DaSh Image Understanding",
                },
            )
    except Exception as exc:
        logger.warning("understand_image: request failed (%s)", exc)
        return _empty_reading(f"request_failed:{exc}")

    if resp.status_code != 200:
        logger.warning("understand_image: HTTP %s — %s", resp.status_code, resp.text[:300])
        return _empty_reading(f"http_{resp.status_code}")

    try:
        raw = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
        data = json.loads(raw)
        if not isinstance(data, dict):
            return _empty_reading("bad_json")
    except Exception as exc:
        logger.warning("understand_image: could not parse the reading (%s)", exc)
        return _empty_reading("bad_json")

    kind = str(data.get("kind") or "").strip().lower()
    if kind not in _KINDS:
        kind = KIND_OTHER
    reading = {
        "kind": kind,
        "description": str(data.get("description") or "").strip()[:400],
        "text_seen": str(data.get("text_seen") or "").strip()[:400],
        "product_query": str(data.get("product_query") or "").strip()[:120],
        "amount": str(data.get("amount") or "").strip()[:20],
        "reference": str(data.get("reference") or "").strip()[:60],
        "readable": bool(data.get("readable", True)),
        "error": "",
    }
    logger.info("understand_image: kind=%s readable=%s product=%r desc=%r",
                reading["kind"], reading["readable"], reading["product_query"],
                reading["description"][:80])
    return reading


def as_customer_turn(reading: dict) -> str:
    """The image, rewritten as the customer's own message so the ordinary text
    pipeline (understanding → product search → brain → order collection) can read
    it. Returns "" when there is nothing legible to act on."""
    if not reading or not reading.get("readable"):
        return ""
    parts = []
    description = (reading.get("description") or "").strip()
    if description:
        parts.append(description)
    query = (reading.get("product_query") or "").strip()
    if query and query.lower() not in description.lower():
        parts.append(f"The product shown is: {query}.")
    seen = (reading.get("text_seen") or "").strip()
    if seen:
        parts.append(f"Text visible in the image: {seen}")
    if not parts:
        return ""
    return "[Customer sent a photo] " + " ".join(parts)


async def detect_payment_screenshot(
    image_url: str = "",
    image_bytes: Optional[bytes] = None,
    mime: str = "",
) -> bool:
    """Back-compatible yes/no wrapper over understand_image() — kept so callers
    that only care about payment proofs don't have to change."""
    reading = await understand_image(image_url=image_url, image_bytes=image_bytes, mime=mime)
    return reading.get("kind") == KIND_PAYMENT


# ── Vendor bills (admin number) ──────────────────────────────────────────────
_BILL_SYSTEM = (
    "You read a purchase invoice (tax invoice) that a VENDOR issued to us. The pages may be "
    "photos or scans. Answer with ONLY a JSON object:\n"
    '  "vendor_name": the SELLER who issued the invoice (letterhead / "For <name>" signature) — '
    "never the Bill To / Ship To / buyer party.\n"
    '  "vendor_gstin": the SELLER\'s 15-character GSTIN, exactly as printed. Never the buyer\'s.\n'
    '  "bill_number": the invoice number, exactly as printed.\n'
    '  "bill_date": invoice date as DD-MM-YYYY.\n'
    '  "lines": one entry per item row, in order: {"wording": the item name/description exactly as '
    'printed (first line only), "qty": number, "rate": price per unit BEFORE GST, "gst_rate": the '
    "total GST % for that row (CGST+SGST, or IGST; 18 if not printed)}.\n"
    '  "total": the grand total including tax, as a number.\n'
    "Copy numbers exactly; Indian grouping like 5,47,800.00 means 547800. If something is "
    "unreadable use null — never invent a number, GSTIN or item."
)


def pdf_text(pdf_bytes: bytes, max_pages: int = 4) -> str:
    """The PDF's own text layer — exact on software-made bills, junk on scans."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(pdf_bytes)
    return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(min(len(pdf), max_pages)))[:6000]


def pdf_pages_as_png(pdf_bytes: bytes, max_pages: int = 4) -> list[bytes]:
    """Scanned PDFs carry a junk text layer, so bills are always read as page images too."""
    import io
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(pdf_bytes)
    pages = []
    for i in range(min(len(pdf), max_pages)):
        buf = io.BytesIO()
        pdf[i].render(scale=2).to_pil().convert("RGB").save(buf, "JPEG", quality=85)
        pages.append(buf.getvalue())
    return pages


async def read_bill(images: list[bytes], text_layer: str = "") -> dict:
    """One vision call over every page of a vendor bill. {} on failure."""
    if not (_OPENROUTER_ENABLED and _OPENROUTER_KEY and images):
        return {}
    hint = (f"\nThe PDF's text layer, exact when it is readable (it is garbage on scans — then trust "
            f"the images):\n{text_layer}" if text_layer.strip() else "")
    content = [{"type": "text", "text": f"The bill, {len(images)} page(s).{hint}"}] + [
        {"type": "image_url", "image_url": {"url": _image_payload("", b, "image/jpeg")}} for b in images]
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                _OPENROUTER_URL,
                json={"model": _VISION_MODEL, **reasoning_off(_VISION_MODEL),
                      "messages": [{"role": "system", "content": _BILL_SYSTEM},
                                   {"role": "user", "content": content}],
                      "max_tokens": 1500, "temperature": 0.0,
                      "response_format": {"type": "json_object"}},
                headers={"Authorization": f"Bearer {_OPENROUTER_KEY}", "Content-Type": "application/json",
                         "HTTP-Referer": "https://mtm-store.com", "X-Title": "DaSh Bill Reading"},
            )
        resp.raise_for_status()
        data = json.loads(resp.json()["choices"][0]["message"]["content"] or "{}")
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("read_bill failed: %s", exc)
        return {}


# ── Staff "Select text" in the chat image preview ─────────────────────────────
_READ_TEXT_SYSTEM = (
    "Transcribe every piece of text visible in this image, top to bottom, one line per "
    "visual line, exactly as printed. Copy numbers, IDs, UPI IDs and reference numbers "
    "character for character — never correct, complete or invent anything. If a value "
    "is cut off or unreadable, write [?] in its place. Output ONLY the transcription."
)


async def read_text(image_bytes: bytes, mime: str = "image/jpeg") -> str:
    """Plain-text transcription of an image so staff can copy a UTR out of a
    screenshot. Raises RuntimeError with a short reason on failure."""
    if not (_OPENROUTER_ENABLED and _OPENROUTER_KEY):
        raise RuntimeError("Image reading is turned off")
    content_type = (mime or "").split(";")[0].strip()
    if not content_type.startswith("image/"):
        content_type = "image/jpeg"
    data_url = f"data:{content_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    async with httpx.AsyncClient(timeout=45) as client:
        resp = await client.post(
            _OPENROUTER_URL,
            json={"model": _VISION_MODEL, **reasoning_off(_VISION_MODEL),
                  "messages": [{"role": "system", "content": _READ_TEXT_SYSTEM},
                               {"role": "user", "content": [
                                   {"type": "image_url", "image_url": {"url": data_url}}]}],
                  "max_tokens": 1200, "temperature": 0.0},
            headers={"Authorization": f"Bearer {_OPENROUTER_KEY}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://mtm-store.com", "X-Title": "DaSh Read Text"},
        )
    if resp.status_code != 200:
        logger.warning("read_text: HTTP %s — %s", resp.status_code, resp.text[:300])
        raise RuntimeError("Could not read the image")
    text = ((resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
    # Models sometimes wrap the answer in a code fence.
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1].strip()
    return text
