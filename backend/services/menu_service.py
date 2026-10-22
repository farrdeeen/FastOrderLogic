"""
services/menu_service.py
────────────────────────
Numbered-text option menus for low-literacy (rural) customers.

The market reality: many customers cannot comfortably type — they are used to
SELECTING options. Every menu is plain WhatsApp text with numbered choices; the
customer replies with a number (or taps-and-types "1"). The option map is stored
in the outgoing message's meta (flow="menu"), so the reply router can decode a
bare "2" deterministically — the same pattern as product_confirm.

Menus ASSIST, never GATE: any free-text message that doesn't parse as a menu
choice falls through to the normal understanding pipeline, so customers who can
type are never slowed down.

All builders are bilingual: Hinglish (Latin script — the dominant chat style)
for any non-English chat language, English otherwise.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

MENU_FLOW = "menu"

# Menu ids
MAIN = "main"
CATEGORIES = "categories"
MODELS = "models"
PRODUCT_NEXT = "product_next"
CONFIRM = "confirm"
ORDER_CONFIRM = "order_confirm"

# Actions the router understands
ACTION_PRODUCT_ENQUIRY = "product_enquiry"
ACTION_ORDER_STATUS = "order_status"
ACTION_SUPPORT = "support"
ACTION_MAIN_MENU = "main_menu"
ACTION_ORDER_PRODUCT = "order_product"
ACTION_PRODUCT_DETAILS = "product_details"
ACTION_YES = "yes"
ACTION_NO = "no"

_DIGIT_EMOJI = {1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣", 5: "5️⃣", 6: "6️⃣", 7: "7️⃣", 8: "8️⃣", 9: "9️⃣"}

# Spoken/typed number words a rural customer might send instead of a digit.
_YES_NO_WORDS = {
    **dict.fromkeys(("yes", "y", "yess", "yea", "yeah", "haan", "han", "ha", "haa", "hn", "ji", "jee",
                     "ok", "okay", "sahi", "theek", "thik", "हाँ", "हां", "जी"), "1"),
    **dict.fromkeys(("no", "nahi", "nhi", "nahin", "na", "नहीं"), "2"),
}

_NUMBER_WORDS = {
    "ek": 1, "एक": 1, "one": 1, "pehla": 1, "pahla": 1, "first": 1,
    "do": 2, "दो": 2, "two": 2, "dusra": 2, "doosra": 2, "second": 2,
    "teen": 3, "तीन": 3, "three": 3, "tisra": 3, "teesra": 3, "third": 3,
    "char": 4, "chaar": 4, "चार": 4, "four": 4,
    "panch": 5, "paanch": 5, "पांच": 5, "five": 5,
    "che": 6, "chhe": 6, "छह": 6, "six": 6,
    "saat": 7, "सात": 7, "seven": 7,
    "aath": 8, "आठ": 8, "eight": 8,
    "nau": 9, "नौ": 9, "nine": 9,
}


def _is_hinglish(language: str) -> bool:
    return (language or "en").lower() != "en"


def _menu_meta(menu_id: str, options: dict, extra: Optional[dict] = None) -> dict:
    meta = {"flow": MENU_FLOW, "menu_id": menu_id, "menu_options": options}
    if extra:
        meta.update(extra)
    return meta


def _render(header: str, options: dict, footer: str = "") -> str:
    lines = [header, ""]
    for key in sorted(options, key=lambda k: int(k)):
        lines.append(f"{_DIGIT_EMOJI.get(int(key), key + '.')} {options[key]['label']}")
    if footer:
        lines += ["", footer]
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# Builders — each returns (text, meta)
# ─────────────────────────────────────────────────────────────────────────────

def build_main_menu(language: str = "en", opener: str = "") -> tuple[str, dict]:
    hi = _is_hinglish(language)
    options = {
        "1": {"label": "Product Enquiry" if not hi else "Product Enquiry (naya product dekhna/kharidna)",
              "action": ACTION_PRODUCT_ENQUIRY},
        "2": {"label": "Order Status" if not hi else "Order Status (mera order kahan hai)",
              "action": ACTION_ORDER_STATUS},
        "3": {"label": "Support / Help" if not hi else "Support / Help (koi dikkat hai)",
              "action": ACTION_SUPPORT},
    }
    header = opener.strip() if opener else (
        "Namaste! 🙏 mTm DaSh Store me swagat hai." if hi else "Hello! 🙏 Welcome to mTm DaSh Store."
    )
    footer = ("Number reply karein (jaise 1) 👇" if hi else "Reply with a number (e.g. 1) 👇")
    return _render(header, options, footer), _menu_meta(MAIN, options)


async def build_category_menu(language: str = "en") -> tuple[str, dict]:
    """Numbered list of catalogue categories (in-stock products only, cap 9),
    plus the standing invitation to just type a model name."""
    from services.product_catalogue import get_catalogue
    hi = _is_hinglish(language)
    catalogue = await get_catalogue()
    cats: list[str] = []
    for p in catalogue:
        c = (p.get("category") or "").strip()
        if c and c not in cats and p.get("in_stock") is not False:
            cats.append(c)
    options = {
        str(i + 1): {"label": c, "kind": "category", "value": c}
        for i, c in enumerate(cats[:9])
    }
    header = ("Kaunsa product chahiye? Category chunein:" if hi
              else "What are you looking for? Pick a category:")
    footer = ("Ya seedha model ka naam likhein (jaise: Mantra MFS110) ✍️" if hi
              else "Or just type the model name (e.g. Mantra MFS110) ✍️")
    return _render(header, options, footer), _menu_meta(CATEGORIES, options)


async def build_model_menu(category: str, language: str = "en") -> tuple[str, dict]:
    """Numbered in-stock models for one category, with price — pick a number."""
    from services.product_catalogue import get_catalogue
    hi = _is_hinglish(language)
    catalogue = await get_catalogue()
    items = [
        p for p in catalogue
        if (p.get("category") or "").strip().lower() == (category or "").strip().lower()
        and p.get("in_stock") is not False
    ]
    options = {}
    for i, p in enumerate(items[:9]):
        price = p.get("effective_price") or p.get("price_display") or ""
        options[str(i + 1)] = {
            "label": f"{p.get('name', '')} — {price}",
            "kind": "product",
            "sku": (p.get("sku") or "").strip(),
            "name": p.get("name") or "",
        }
    if not options:
        return "", {}
    header = (f"{category} me ye models available hain, number chunein:" if hi
              else f"Available {category} models — pick a number:")
    return _render(header, options), _menu_meta(MODELS, options, {"category": category})


def build_product_next_menu(product_name: str, sku: str, language: str = "en") -> tuple[str, dict]:
    """Labeled next steps right after a product card is shared."""
    hi = _is_hinglish(language)
    options = {
        "1": {"label": ("Order karein ✅" if hi else "Place order ✅"), "action": ACTION_ORDER_PRODUCT},
        "2": {"label": ("Aur jaankari / specifications 📋" if hi else "More details / specifications 📋"),
              "action": ACTION_PRODUCT_DETAILS},
        "3": {"label": ("Wapas main menu 🔙" if hi else "Back to main menu 🔙"), "action": ACTION_MAIN_MENU},
    }
    header = (f"*{product_name}* ke liye aage kya karein?" if hi
              else f"What next for *{product_name}*?")
    return _render(header, options), _menu_meta(PRODUCT_NEXT, options, {"sku": sku, "product": product_name})


def build_confirm_menu(question: str, language: str = "en", extra_meta: Optional[dict] = None) -> tuple[str, dict]:
    """Generic labeled YES/NO — used wherever the bot needs a confirmation from a
    low-literacy customer instead of expecting a typed 'haan/yes'."""
    hi = _is_hinglish(language)
    options = {
        "1": {"label": ("Haan ✅" if hi else "Yes ✅"), "action": ACTION_YES},
        "2": {"label": ("Nahi ❌" if hi else "No ❌"), "action": ACTION_NO},
    }
    return _render(question, options), _menu_meta(CONFIRM, options, extra_meta)


_OPTION_LINE = re.compile(r"^\s*(\d\ufe0f?\u20e3|\d[.)])")


def build_order_confirm_menu(summary: str, language: str = "en") -> tuple[str, dict]:
    """The cart summary's closing options, owned by code: 1 places the order, 2 means
    the items are wrong, 3 means only the address changes. Each option carries the
    customer's meaning as a rewrite, so "2" never gets read as "change address"
    (live: a "Nhi" to the summary was asked for a new address). Any options the
    model wrote at the end are dropped first — item lines carry a ₹, options don't."""
    hi = _is_hinglish(language)
    lines = (summary or "").rstrip().splitlines()
    while lines and (not lines[-1].strip() or (_OPTION_LINE.match(lines[-1]) and "₹" not in lines[-1])):
        lines.pop()
    options = {
        "1": {"label": "Haan ✅" if hi else "Yes ✅",
              "rewrite": ("Haan, sab sahi hai — order place kar do" if hi
                          else "Yes, everything is correct — place the order")},
        "2": {"label": "Nahi ❌" if hi else "No ❌",
              "rewrite": ("Nahi, order ke items galat hain — mujhe items change karne hain, address sahi hai" if hi
                          else "No, the items in the order are wrong — I want to change the items; the address is fine")},
        "3": {"label": "Address change karna hai 🏠" if hi else "Change address 🏠",
              "rewrite": ("Items sahi hain, bas delivery address change karna hai" if hi
                          else "The items are correct, I just want to change the delivery address")},
    }
    return _render("\n".join(lines), options), _menu_meta(ORDER_CONFIRM, options)


# ─────────────────────────────────────────────────────────────────────────────
# Parsing — decode the customer's reply against the last menu shown
# ─────────────────────────────────────────────────────────────────────────────

def parse_menu_choice(message: str, menu_meta: Optional[dict]) -> Optional[dict]:
    """Match the reply to an option of the last menu. Returns the option dict
    (plus '_key' and '_menu_id') or None → caller falls through to free text.

    Accepts: bare digits ("2"), decorated digits ("2)", "2.", "02", "2️⃣"),
    number words ("do", "ek", "one"), and an option-label word match ("order
    status", "support"). A number larger than the option count is NOT a choice
    (it's probably a quantity or pincode) — returns None."""
    if not menu_meta or menu_meta.get("flow") != MENU_FLOW:
        return None
    options = menu_meta.get("menu_options") or {}
    if not options:
        return None
    text = (message or "").strip().lower()
    if not text:
        return None

    def _found(key: str) -> Optional[dict]:
        opt = options.get(key)
        if not isinstance(opt, dict):
            return None
        return {**opt, "_key": key, "_menu_id": menu_meta.get("menu_id") or "",
                "_menu_meta": menu_meta}

    # Keycap emoji ("2️⃣") → digit
    text_clean = text.replace("️⃣", "").replace("⃣", "")
    # Bare/decorated digit — the whole message must be ONE number, nothing else.
    m = re.fullmatch(r"[^\w\d]*0*(\d{1,2})[^\w\d]*", text_clean)
    if m:
        return _found(str(int(m.group(1))))

    # Number words ("ek", "do", "one") as the whole message.
    word = re.sub(r"[^\wऀ-ॿ]+", "", text_clean)
    if word in _NUMBER_WORDS:
        return _found(str(_NUMBER_WORDS[word]))
    # A Yes/No menu answered in words. "Yes" is under the 4-char label floor
    # below, so it used to fall through to free text and skip the confirmed
    # share (live: the customer typed "Yes", got a text reply and no photo).
    if menu_meta.get("menu_id") in (CONFIRM, ORDER_CONFIRM) and word in _YES_NO_WORDS:
        return _found(_YES_NO_WORDS[word])

    # Option-label match: message words ⊆ one option's label words (e.g. customer
    # types "order status" or "support"). Require ≥1 word of ≥4 chars to avoid
    # matching stray "ok"/"hi", and a UNIQUE best option.
    msg_words = {w for w in re.sub(r"[^0-9a-zऀ-ॿ]+", " ", text_clean).split() if len(w) >= 4}
    if msg_words:
        matches = []
        for key, opt in options.items():
            label_words = set(re.sub(r"[^0-9a-zऀ-ॿ]+", " ",
                                     str(opt.get("label") or "").lower()).split())
            if msg_words & label_words == msg_words:
                matches.append(key)
        if len(matches) == 1:
            return _found(matches[0])

    return None
