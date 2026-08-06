"""
services/marketing/images.py
────────────────────────────
Image generation for the Content Creator, via OpenRouter.

Storage follows services/reels/config.py exactly: files land under the gitignored
backend/media tree and are served by routes/media.py, so a generated creative
survives `git clean -fd` on deploy and has a public URL.

That public URL is not incidental — Instagram's Graph API fetches the image from
a URL we give it rather than accepting an upload, so a creative that is not
publicly reachable cannot be published at all. /media/* is deliberately
unauthenticated for this reason (see routes/media.py); paths carry a uuid, so a
draft is unguessable rather than merely unlisted.

OpenRouter's image support is reached through the ordinary chat/completions
endpoint with `modalities: ["image", "text"]` — the model returns the image
inline as a data URI or an https URL. Both shapes are handled, because which one
comes back varies by model and has changed before.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from . import config, wallet

logger = logging.getLogger(__name__)

# Reuse the reels media layout rather than inventing a second one.
try:
    from services.reels import config as reels_config

    MEDIA_ROOT = reels_config.MEDIA_ROOT
    public_url = reels_config.public_url
except Exception:  # pragma: no cover - reels package should always be present
    MEDIA_ROOT = Path(__file__).resolve().parents[2] / "media"

    def public_url(path) -> str:
        return "/media/" + str(Path(path).name)


CREATIVES_DIR = MEDIA_ROOT / "marketing" / "creatives"

_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}

_DATA_URI = re.compile(r"^data:(?P<mime>image/[a-z+]+);base64,(?P<data>.+)$", re.I)


class ImageError(RuntimeError):
    """Generation failed. The message is surfaced to the admin verbatim.

    `transient` says whether a retry could succeed. It is set explicitly at the
    raise site rather than inferred from the message: a wallet halt carries the
    admin's own wording ("paused for the weekend"), which no keyword list can be
    relied on to recognise, and mistaking it for a permanent failure buries work
    that should simply have waited.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def _extract_images(body: dict) -> List[Tuple[str, bool]]:
    """Pull (value, is_data_uri) pairs out of a completion response.

    OpenRouter has returned images in three different places across model
    families, so all three are checked rather than assuming the current one:
      • message.images[].image_url.url        (the documented shape)
      • message.content[] blocks of type image_url
      • a bare data: URI sitting in message.content as text
    """
    choices = body.get("choices") or []
    message = (choices[0].get("message") if choices else {}) or {}
    found: List[Tuple[str, bool]] = []

    for item in message.get("images") or []:
        if not isinstance(item, dict):
            continue
        url = ((item.get("image_url") or {}) if isinstance(item.get("image_url"), dict)
               else {}).get("url") or item.get("url")
        if url:
            found.append((str(url), bool(_DATA_URI.match(str(url)))))

    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in {"image_url", "image"}:
                url = ((block.get("image_url") or {}) if isinstance(block.get("image_url"), dict)
                       else {}).get("url") or block.get("url") or block.get("data")
                if url:
                    found.append((str(url), bool(_DATA_URI.match(str(url)))))
    elif isinstance(content, str) and _DATA_URI.match(content.strip()):
        found.append((content.strip(), True))

    return found


def _save_bytes(raw: bytes, mime: str, creative_id: str) -> Path:
    CREATIVES_DIR.mkdir(parents=True, exist_ok=True)
    ext = _EXT_BY_MIME.get(mime.lower(), ".png")
    # The uuid is what keeps an unapproved draft unguessable on a public path.
    path = CREATIVES_DIR / f"{creative_id}-{uuid.uuid4().hex[:12]}{ext}"
    path.write_bytes(raw)
    return path


def _materialise(value: str, is_data_uri: bool, creative_id: str) -> Path:
    if is_data_uri:
        match = _DATA_URI.match(value)
        if not match:
            raise ImageError("the model returned a malformed data URI")
        try:
            raw = base64.b64decode(match.group("data"), validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ImageError(f"could not decode the returned image ({exc})") from exc
        return _save_bytes(raw, match.group("mime"), creative_id)

    try:
        resp = requests.get(value, timeout=config.HTTP_TIMEOUT_SECONDS)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise ImageError(f"could not download the generated image ({exc})") from exc
    mime = (resp.headers.get("Content-Type") or "image/png").split(";")[0].strip()
    return _save_bytes(resp.content, mime, creative_id)


LAYOUT_POSTER = "poster"
LAYOUT_PHOTO = "photo"
LAYOUT_SCENE = "scene"
LAYOUTS = (LAYOUT_POSTER, LAYOUT_PHOTO, LAYOUT_SCENE)

# Upper bound on reference photographs sent with one generation: up to three per
# product across at most two products. Past three per product the fidelity stops
# improving and every extra image is billed as input on every run.
MAX_REFERENCE_IMAGES = 6

# Extensions the image API will fetch, matched EXACTLY — the check upstream is
# case-sensitive, so a file served as `.JPEG` is refused even though JPEG is a
# listed format. One unusable reference URL fails the whole request with HTTP
# 400, so a single oddly-named catalogue photo took the entire creative down
# rather than costing it one reference.
#
# Live catalogue at the time of writing: 410 images across visible products, of
# which 6 `.avif` (genuinely unsupported) and 1 `.JPEG` (case) were rejected —
# affecting product ids 15, 88, 109 and 136. Small, but those four products
# could not have a creative generated at all.
_FETCHABLE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _fetchable(url: str) -> bool:
    """Whether the image API will accept this reference URL."""
    path = str(url).split("?", 1)[0].split("#", 1)[0]
    return path.endswith(_FETCHABLE_EXTENSIONS)

# Brand palette for the poster layout. mTm's storefront creatives are dark green
# and white with a gold accent; naming it beats letting the model pick a colour
# scheme afresh on every generation, which is what makes a feed look incoherent.
_BRAND_STYLE = (
    "Brand style: deep forest green and white with a gold/amber accent for "
    "emphasised words. Clean, modern, high-contrast Indian e-commerce look."
)

# The single most important constraint. The reference photographs are of real
# hardware the store actually ships; a creative that "improves" the product is
# worse than useless, because a customer receives the unimproved one.
_REFERENCE_FIDELITY = (
    "The attached photographs are the REAL products. Reproduce each product's "
    "exact shape, proportions, colour, materials, buttons, ports, lens count, "
    "antennas and printed branding precisely as photographed. Do not redesign, "
    "restyle, simplify, embellish or invent any part of the hardware, and do not "
    "substitute a similar-looking product. "
    # Catalogue photography is shot for a product page, so a good number of the
    # reference images are packaging shots. Reproduced faithfully, they put a
    # cardboard box in the middle of the creative.
    "Show ONLY the device itself: exclude the retail box, packaging, printed "
    "inserts, chargers, cables and accessories visible in the photographs, unless "
    "the product being advertised is itself a cable or an accessory."
)

_REFERENCE_RULE = (
    _REFERENCE_FIDELITY
    + " You may relight, rescale and rotate it slightly and cut it out onto the "
    "new background — nothing more."
)

# Same fidelity, opposite compositing instruction. A scene wants the device
# standing in the room — lit by that room, casting a real shadow on a real
# counter. Telling the model to cut it out (which is right for a poster) is what
# produces a product floating unconvincingly in front of a photograph.
_REFERENCE_RULE_SCENE = (
    _REFERENCE_FIDELITY
    + " The device must sit physically IN the scene rather than be pasted onto "
    "it: resting on the real surface, lit by that room's own light, casting a "
    "correct contact shadow, at a size and angle that make sense for where it is. "
    "Its identity is fixed by the photographs; only its lighting, angle and scale "
    "may change to fit the scene."
)

# What a scene creative is FOR. A cut-out on a flat background says what a product
# is; a shopkeeper handing over a receipt says what it does for you, which is the
# thing a buyer is actually deciding about. The catalogue already knows the answer
# — every product carries use_cases and industries — so the setting is looked up
# rather than imagined.
_SCENE_RULE = (
    "This is a real-world usage photograph, not a studio shot and not a cut-out on "
    "a flat background. Show the product actually being USED, in the setting "
    "described above, by the people who use it. Build a believable Indian scene: "
    "real surfaces and real locations of whatever kind that setting calls for — a "
    "shop counter, a bank branch, an office desk, a train, a kitchen, a street — "
    "with natural light for the time and place, ordinary clothing and ordinary "
    "props. People must look natural and be doing something purposeful with the "
    "product — not posing beside it and not looking at the camera. Faces may be "
    "partially out of frame; hands interacting with the product are wanted. "
    # The V380 shop scene came back reading as stock photography: everyone
    # arranged, everything tidy, every face lit. What makes a photograph look
    # real is the mess — so ask for the mess by name rather than asking for
    # "commercial editorial", which is what produced the posed version.
    "Shoot it as CANDID DOCUMENTARY photography, as if the photographer walked in "
    "and took one frame without anyone arranging themselves. It must not look "
    "like stock photography or an advertisement: nobody posed, nobody centred for "
    "the camera, no perfect symmetry, no one smiling at nothing. Include the "
    "ordinary imperfections of a real place — worn and scuffed surfaces, cables "
    "and clutter where they really accumulate, uneven and patchy lighting, a "
    "cropped shoulder or a passer-by half in frame, slight motion blur on a moving "
    "hand. Real people with real skin texture and everyday clothing that has been "
    "worn before. Natural available light with its own colour cast, not an evenly "
    "lit set. Shot on a fast prime lens: shallow depth of field with the product "
    "sharp and the background falling off softly, with the faint grain and slight "
    "imperfection of an actual photograph."
)

# The failure this exists to stop is visible on the Dash iSH58 creative: the model
# printed a receipt covered in invented gibberish lettering. Anything the product
# itself prints or displays is exactly where a generator invents text.
_SCENE_TEXT_RULE = (
    "Any surface the product itself prints or displays — receipt paper, a screen, "
    "a label, a printout, a display panel — must be shown BLANK, or motion-blurred, "
    "or angled away from the camera, or too small and out of focus to read. Never "
    "render invented lettering, fake receipt lines, placeholder numbers or gibberish "
    "text on it: unreadable is correct, fake is not. "
    # Tightened after a generated commuter scene came back with "Bi. Cheget" under
    # the phone's charging ring: the model had obeyed "no paragraphs" and then
    # written two small fake words anyway. A wordless icon is what was wanted.
    "A screen may show a simple wordless graphic — a charging ring, a battery "
    "icon, a progress arc — but NO words and NO numerals anywhere on it. "
    # And an approximated logo is worse than none: a smeared "QUANTRON" reads as a
    # counterfeit of the store's own product.
    "The product's own printed branding must be reproduced exactly as it appears "
    "in the reference photographs, or left off the visible face entirely. Never "
    "approximate a brand name into similar-looking letterforms. "
    # The Raivens receiver carries a printed spec-and-serial sticker. Asked to
    # reproduce the device faithfully, the model reproduced the STICKER as
    # invented characters — "Sonckt: 3300CINSPPKFPAO6" — which reads as a
    # counterfeit label on the store's own product.
    "The same applies to any label, sticker, nameplate, barcode, QR code or "
    "serial block printed on the device: copy it exactly from the reference "
    "photographs, or turn it away from the camera, or let it fall out of focus. "
    "Never fill one in with invented characters or a made-up serial number. "
    "The same applies to shop signage, posters and packaging in the background — "
    "keep them blank or blurred. No competitor logos, no watermarks."
)

_TEXT_RULE = (
    "Typography must be crisp, correctly spelled and fully legible at feed size. "
    "Every piece of text must fit completely inside the canvas with a clear margin: "
    "never let a word, line or label run off an edge, overlap another element, or "
    "end mid-word — if something does not fit, set it smaller or use fewer words. "
    "Keep all body copy to short labels; do not typeset paragraphs or sentences of "
    "product description onto the creative. "
    "Use ONLY the words given above — do not invent any other text, specification, "
    "model number, price, percentage, rating, offer or claim. Never render a price "
    "or a currency symbol anywhere on the creative. No lorem ipsum, no placeholder "
    "text, no gibberish lettering, no hands, no people, no competitor logos."
)

# The three fixed blocks of the split-panel grammar, shared by the one-product
# scene and the two-product one. Held as constants rather than copied because the
# two builders have to stay the same creative: a wording fix made in one and
# missed in the other is how a layout quietly grows two personalities.
_SPLIT_PANEL_OPENING = (
    "Create a square split-panel marketing creative for an Indian "
    "consumer-electronics brand, divided by one clean vertical edge into two "
    "panels that must read as two distinct images, never blended into each "
    "other and never repeated."
)

# Said before the panels are described, because the description is where the leak
# came from: a Raivens creative came back with "LEFT PANEL (40%)" and "RIGHT PANEL
# (60%)" typeset across the bottom of the artwork. The model read the structural
# headings as copy to set.
_PANEL_WORDS_ARE_NOT_COPY = (
    "Everything that follows about panels, sides, widths and percentages is "
    "INSTRUCTION describing how to build the picture. None of those words — "
    "not 'panel', not 'left', not 'right', not any percentage — may appear as "
    "text in the image. The only words to render are the ones explicitly "
    "quoted later as copy."
)

_SPLIT_PANEL_FINISH = (
    "Square composition suitable for an Instagram feed post. Both panels "
    "photorealistic — no illustration, no 3D render look, and nothing that "
    "reads as AI-generated: no waxy skin, no impossible reflections, no "
    "extra fingers, no melted lettering, no duplicated faces in a crowd. One "
    "vertical split only: never a grid, never a third panel, never a repeated "
    "copy of either image."
)

# The same discipline for a scene, minus the ban on people — a usage photograph
# with nobody in it is the studio shot we are trying to get away from.
_OVERLAY_TEXT_RULE = (
    "The copy sits on its own clean panel background, never scattered across a "
    "photograph, never over a face and never over the product itself. Keep it "
    "to the words given above, spelled exactly, fully inside the canvas with a "
    "clear margin, and legible at feed size — set it smaller or use fewer words "
    "rather than letting anything clip or run off an edge. Invent no other text, "
    "specification, model number, price, percentage, rating, offer or claim, and "
    "never render a price or a currency symbol anywhere."
)


def _shorten(text: str, width: int) -> str:
    """Trim to `width` on a word boundary, never mid-word.

    A hard slice produced labels like "Stable Dual Antenna Conn" — which the model
    then rendered faithfully, so the creative looked like it had a text-overflow
    bug. Dropping the last whole word reads as a deliberate short label instead.
    """
    text = text.strip()
    if len(text) <= width:
        return text
    cut = text[:width]
    if " " in cut:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" -–—,;:")


# Catalogue names are written to be found, not to be set on a canvas. Two live
# rows: "Dash iSH58 Thermal Receipt Printer | Dual Bluetooth & USB Connectivity |
# 58mm" and "Mantra L1 MFS110 Biometric Fingerprint Scanner with RD Service for
# Aadhaar, Banking & eKYC". Every other layout sidesteps this — a scene renders no
# name at all and the poster's headline is the agent's own words — but a pair has
# to be labelled to be legible, and ninety characters of search title is not a
# label. The keyword tail is where the length lives, so that is what comes off.
_NAME_TAIL = re.compile(r"\s+(?:with|for|featuring|including)\s+", re.IGNORECASE)


def _display_name(item: Dict[str, Any], width: int = 40) -> str:
    """The product's name, trimmed to something that fits beside its photograph.

    Only ever shortened, never reworded: what is left is a true prefix of the
    catalogue name, so the creative cannot end up naming a product the store does
    not list.
    """
    name = " ".join(str(item.get("name") or "").split())
    name = name.split("|")[0].strip(" -–—,")
    if len(name) > width:
        name = _NAME_TAIL.split(name, 1)[0].strip(" -–—,")
    if len(name) > width:
        name = name.split(",")[0].strip()
    return _shorten(name, width)


def _clean_lines(value: Any, limit: int, width: int = 60) -> List[str]:
    """Normalise a list-or-string field into short display lines.

    `width` is a layout constraint, not a data one: a label longer than the row it
    sits in comes back clipped by the image model, which looks like a rendering
    bug rather than a long label.

    Labels that already fit are preferred over longer ones that would need
    trimming — the catalogue's key_benefits lists are long and mixed, so there is
    usually a naturally short phrase available further down the list.
    """
    if isinstance(value, str):
        items = [part for part in re.split(r"[\n;|]+", value)]
    elif isinstance(value, (list, tuple)):
        items = [str(part) for part in value]
    else:
        return []

    cleaned = []
    for item in items:
        text = " ".join(str(item).split()).strip(" -•*")
        if text and text not in cleaned:
            cleaned.append(text)

    fits = [t for t in cleaned if len(t) <= width]
    if len(fits) >= limit:
        return fits[:limit]
    # Not enough short ones: keep document order, trimming what must be trimmed.
    out = []
    for text in cleaned:
        shortened = _shorten(text, width)
        if shortened and shortened not in out:
            out.append(shortened)
        if len(out) >= limit:
            break
    return out


# Specification keys that say nothing to a buyer on a creative. Model and brand
# are already the headline; the rest are catalogue bookkeeping.
_SPEC_SKIP_KEYS = {
    "model", "brand", "name", "product name", "product type", "manufacturer",
    "series", "version", "sku", "part number", "hsn", "hsn code", "ean", "upc",
    "country of origin", "material", "colour", "color",
}
_SPEC_SKIP_VALUES = {"yes", "no", "na", "n/a", "-", "--", "true", "false", "none"}

# An opaque catalogue token like "N1.2LBUQ": no space and no lowercase letter.
# Real specification values read as language or as measurements — "USB 2.0",
# "500 DPI / 256 Gray Level", "70mm/s(Max)" — and all of them carry one or the
# other. This is what keeps "Version: N1.2LBUQ" off a published creative.
_OPAQUE_CODE = re.compile(r"^[^a-z\s]+$")


def _spec_lines(item: Dict[str, Any], limit: int, width: int = 30) -> List[str]:
    """The product's real specifications as short "Key: Value" labels.

    product_specifications is the most concrete thing the catalogue holds — "Print
    Speed: 70mm/s(Max)", "Resolution: 500 DPI" — and it was the one rich field
    build_prompt never read. A creative carrying two real specs is worth more to a
    shop owner than three adjectives, and because every value is looked up, none of
    them can be invented.

    It is filtered, not just read. These rows are maintained for a product page,
    where a junk row is merely noise; on a creative it is published noise. The live
    catalogue's iSH58 rows include "USB Sand: Yes" and "Version: N1.2LBUQ", which
    would otherwise have been rendered onto the artwork as headline specifications.

    Specs whose label is long are skipped rather than trimmed: half a
    specification is worse than none, since the reader cannot tell it was cut.
    """
    out: List[str] = []
    for entry in item.get("specifications") or []:
        if not isinstance(entry, dict):
            continue
        key = " ".join(str(entry.get("key") or "").split()).strip(" :")
        value = " ".join(str(entry.get("value") or "").split()).strip()
        if not key or not value:
            continue
        if key.lower() in _SPEC_SKIP_KEYS or value.lower() in _SPEC_SKIP_VALUES:
            continue
        if _OPAQUE_CODE.match(value):
            continue

        label = f"{key}: {value}"
        if len(label) > width:
            # Catalogue values are often several facts in one cell —
            # "500 DPI / 256 Gray Level", "ANSI-378, ISO 19794-2". Keeping the
            # first is a complete, true specification; skipping the row loses the
            # best one this product has, which is how "Resolution: 500 DPI" ended
            # up dropped in favour of "Platen Area: 16 x 18 mm".
            head = re.split(r"\s*[/,;|]\s*", value, 1)[0].strip()
            label = f"{key}: {head}"
        if len(label) > width or label in out:
            continue
        out.append(label)
        if len(out) >= limit:
            break
    return out


# Categories whose setting is decided by the category, not by the product's own
# use_cases. Everything in CSP Bank Hardware is sold to one buyer doing one job —
# a Bank Customer Service Point operator serving villagers — and that is the
# scene, whatever the individual product record happens to say.
#
# This exists because use_cases is written per product and drifts from what the
# store actually sells the thing FOR. The Raivens GPS 8.0 sits in this category
# and its use_cases read "Vehicle Tracking, Fleet Management, GIS Mapping", so it
# was rendered as a truck driver's dashboard device — while its own description
# says "banking-grade geotagging, deployed in BOB, SBI, BOI, CBI & UPGB Bank".
# The category knew; the use_cases did not.
_CSP_SCENE = (
    "This product is Bank CSP hardware — it is sold to Customer Service Point "
    "operators, Bank Mitras and CSC/kiosk operators, and to nobody else. The "
    "setting is therefore fixed: a small Indian CSP / Bank Mitra shop. A modest "
    "counter in a village or small-town high street, the operator on one side "
    "behind a laptop or desktop, an ordinary customer on the other side being "
    "served — an Aadhaar authentication, an AEPS cash withdrawal, a passbook "
    "being updated, a receipt handed across. Bank signage and scheme posters on "
    "the wall behind, a cash drawer, a queue of one or two people waiting, "
    "everyday clothing, a ceiling fan, daylight from the shopfront. Do NOT place "
    "this product in a corporate office, a modern retail chain, a warehouse, a "
    "vehicle or a home: it belongs at a CSP counter."
)

_CATEGORY_SCENES = {
    "csp bank hardware": _CSP_SCENE,
}


def _category_scene(items: List[Dict[str, Any]]) -> str:
    """A setting fixed by the product's category, or '' if none applies."""
    for item in items or []:
        for name in item.get("categories") or []:
            rule = _CATEGORY_SCENES.get(" ".join(str(name).lower().split()))
            if rule:
                return rule
    return ""


def _scene_brief(spec: Dict[str, Any], items: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Where this product is used, and by whom — as the agent wrote it.

    Deliberately no synthesised fallback. An earlier version stitched a sentence
    out of the catalogue lists and produced "a working bank csp receipt printing",
    which is worse than saying nothing: the model renders the grammar it is given.
    When these come back empty, _build_scene_prompt hands over the real use_cases
    and industries lists and lets the image model pick the most photographable
    one — the data is descriptive enough for that (this product's use_cases
    include "Bank CSP receipt printing" and "Counter billing operations").
    """
    return (
        " ".join(str(spec.get("scene") or "").split()).strip(),
        " ".join(str(spec.get("audience") or "").split()).strip(),
    )


def build_prompt(spec: Dict[str, Any]) -> str:
    """Turn a creative row's payload into an image prompt.

    Three layouts, because "a creative" means three different things here:

      scene  — a split panel: the product clean and focused on the left, and on
        the right a photograph of it being used, in the setting the catalogue
        says it is used in, by the people who use it — the thermal printer on a
        shop counter, the CSP handing over a withdrawal receipt. The default,
        because a buyer needs both halves: what the thing is, and what it does
        for them.
      poster — a designed marketing graphic: headline, per-product feature
        callouts, real specification rows, a benefit strip, brand colours. For
        when the specifications ARE the message.
      photo  — a clean product shot on a plain background, no lettering. Still
        wanted for ad sets and catalogue images, where a text-heavy creative
        reads as an ad and performs worse.

    This module used to hard-code the `photo` behaviour and end every prompt with
    "no text, no words, no letters" — so every creative came back as a bare
    product shot no matter what copy the agent had written. The headline, body and
    angle were generated, stored, and then thrown away at render time.

    `spec["products"]` is a list, so two selected products become one creative
    rather than two unrelated posts: a poster gives them a stacked panel each, and
    a scene puts both of them in one photograph, in focus together. Each entry
    carries its own catalogue facts (key_benefits, use_cases, compatible_with),
    which is what turns a generic layout into the product-specific one the store
    hand-makes.

    Copy is never invented here. Every line comes from the agent (which wrote it
    from the catalogue) or from the catalogue row itself, and the prompt says so —
    an image model asked to fill in a spec sheet will happily draw a fake model
    number. Price is deliberately absent from the creative in every layout: a
    rendered price goes stale the moment the store changes it, and a published
    graphic cannot be quietly corrected.
    """
    # An admin who read the prompt in the approval preview and rewrote it gets
    # exactly what they wrote. This is the point of showing it at all: the
    # residual faults in a render — an invented serial on a label, a wrong
    # setting — are visible in the instruction before any money is spent, and
    # the person reviewing is the one who can see them.
    override = str(spec.get("image_prompt_override") or "").strip()
    if override:
        return override

    items = spec.get("products") or []
    if not items:
        # Single-product row written before `products` existed, or an agent that
        # only named the product. Rebuild the one-item shape so there is exactly
        # one code path below.
        items = [{
            "name": spec.get("product") or "",
            "brand": spec.get("product_brand") or "",
            "model": spec.get("product_model") or "",
            "short_description": spec.get("product_description") or "",
        }]

    angle = str(spec.get("angle") or "").strip()
    layout = str(spec.get("layout") or LAYOUT_SCENE).strip().lower()
    if layout not in LAYOUTS:
        layout = LAYOUT_SCENE
    has_reference = bool(spec.get("reference_image_urls") or spec.get("reference_image_url"))

    # Three or more products cannot be photographed being used at once without
    # the frame becoming a picture of none of them, so that many is still
    # corrected to the poster's stacked panels rather than obeyed. Two is the
    # exception, and it has its own builder: a pair is usually sold as a pair
    # because it is USED as a pair, and refusing it a scene threw away the one
    # picture that shows why they belong together.
    if layout == LAYOUT_SCENE and len(items) > 2:
        layout = LAYOUT_POSTER

    if layout == LAYOUT_SCENE:
        if len(items) > 1:
            return _build_duo_scene_prompt(spec, items, angle, has_reference)
        return _build_scene_prompt(spec, items, angle, has_reference)

    if layout == LAYOUT_PHOTO:
        names = ", ".join(str(i.get("name") or "") for i in items if i.get("name"))
        parts = [
            f"Professional product marketing photograph of: {names}.",
            "Clean modern commercial studio lighting, uncluttered background, "
            "sharp focus on the product, shallow depth of field, photorealistic.",
            "Square composition suitable for an Instagram feed post, with clear "
            "empty space in the lower third where a caption can be placed later.",
        ]
        if len(items) > 1:
            parts.append(
                f"Show all {len(items)} products together in one balanced "
                "arrangement, each clearly visible and none overlapping another."
            )
        if angle:
            parts.append(f"The image should convey: {angle}.")
        if has_reference:
            parts.append(_REFERENCE_RULE)
        parts.append(
            "No text, no words, no letters, no numbers, no logos overlaid, "
            "no watermarks, no hands, no people."
        )
        return " ".join(parts)

    headline = str(spec.get("headline") or "").strip() or str(items[0].get("name") or "")
    subheadline = str(spec.get("subheadline") or spec.get("body") or "").strip()
    cta = str(spec.get("cta") or "").strip()
    style_notes = str(spec.get("style_notes") or "").strip()
    multi = len(items) > 1

    parts = [
        "Design a premium square social-media marketing creative for an Indian "
        "consumer-electronics brand — a finished, agency-quality promotional "
        "graphic of the kind a brand posts to Instagram, not a bare product photo.",
    ]

    if multi:
        parts.append(
            f"This creative features {len(items)} products together as a series. "
            "Give each product its own clearly separated panel or band, stacked "
            "vertically, with that product's own photograph, its own name as a "
            "panel heading, and its own feature list. Both panels share one "
            "headline at the top and one benefit strip at the bottom."
        )
    parts.append(
        "Structure the layout in clear zones: a headline area at the top, the "
        "product hero area, a feature-callout area, and a slim benefit strip "
        "across the bottom. Generous margins, strong visual hierarchy, nothing "
        "touching the edges."
    )

    parts.append(
        f'Main headline, large and dominant at the top, render exactly: "{headline}".'
    )
    if subheadline:
        parts.append(f'Supporting line under the headline, exactly: "{subheadline}".')

    for index, item in enumerate(items, start=1):
        label = "Product" if not multi else f"Product {index}"
        name = str(item.get("name") or "").strip()
        bits = [f'{label}: "{name}"']
        if item.get("brand"):
            bits.append(f'brand "{str(item["brand"]).strip()}"')
        if item.get("model"):
            bits.append(f'model "{str(item["model"]).strip()}"')
        parts.append(". ".join([" · ".join(bits)]) + ".")

        # Per-product callouts: the agent's own labels win; otherwise the
        # catalogue's key_benefits, which are already written as short phrases.
        features = _clean_lines(item.get("features"), 6, width=24)
        if not features and not multi:
            features = _clean_lines(spec.get("features"), 6, width=24)
        if not features:
            features = _clean_lines(item.get("key_benefits"), 6, width=24)
        if features:
            rendered = "; ".join(f'"{f}"' for f in features)
            parts.append(
                f"Its feature callouts, exactly {len(features)} of them, each a "
                f"small flat line-art icon beside its label. Labels verbatim, in "
                f"order: {rendered}. Render each label once, on its own row, in "
                "full — never merge two labels into one row, never repeat a label, "
                "never add a label that is not listed, and never clip, truncate or "
                "abbreviate one. Size the rows to fit the longest label."
            )
        elif item.get("short_description"):
            # SOURCE MATERIAL, not copy. Handed over without this framing the model
            # sets the whole paragraph as a line of body text and runs it off the
            # edge of the canvas.
            parts.append(
                "Write three short benefit callouts with flat line-art icons, each "
                "label at most 24 characters, derived from the following product "
                "description. The description is reference material only — do NOT "
                "render its sentences anywhere on the creative, and invent nothing "
                f'beyond it: "{str(item["short_description"])[:400]}".'
            )

    strip = _clean_lines(spec.get("benefit_strip"), 5, width=22)
    if not strip:
        strip = _clean_lines(items[0].get("use_cases"), 5, width=22)
    if strip:
        rendered = "; ".join(f'"{s}"' for s in strip)
        parts.append(
            f"Across the bottom, a slim horizontal strip of {len(strip)} small "
            f"icon-and-label pairs, labels verbatim: {rendered}."
        )

    # The catalogue's real product_specifications rows. These were never sent to
    # the image model, so a "spec-forward" poster carried adjectives where it
    # could have carried "Print Speed: 90mm/sec" — the thing a shop owner is
    # actually comparing. Looked up, so none of it can be invented.
    if not multi:
        spec_rows = _spec_lines(items[0], 4, width=30)
        if spec_rows:
            parts.append(
                "Include a small specifications block, set apart from the feature "
                f"callouts, listing exactly these {len(spec_rows)} rows verbatim: "
                + "; ".join(f'"{s}"' for s in spec_rows)
                + ". Set them smaller than the feature labels — they are supporting "
                "detail, not the headline."
            )

    compat = _clean_lines(items[0].get("compatible_with"), 4, width=24)
    if compat and not multi:
        parts.append(
            "Include a small 'Compatible with' row listing exactly: "
            + "; ".join(f'"{c}"' for c in compat) + "."
        )

    parts.append(
        "The product photographs are the hero of the composition: large, sharply "
        "lit, cleanly cut out, with a soft contact shadow so they sit on the "
        "background rather than float."
    )
    if has_reference:
        parts.append(_REFERENCE_RULE)
        if multi:
            parts.append(
                "The attached photographs are grouped by product in the order the "
                "products are listed above. Keep each product's identity distinct — "
                "do not blend features of one product into another."
            )

    if cta:
        parts.append(f'Call-to-action button or ribbon reading exactly: "{cta}".')
    if angle:
        parts.append(f"The creative should convey: {angle}.")

    parts.append(_BRAND_STYLE)
    if style_notes:
        parts.append(f"Art direction from the client: {style_notes}.")
    parts.append(_TEXT_RULE)
    return " ".join(parts)


def _build_scene_prompt(
    spec: Dict[str, Any],
    items: List[Dict[str, Any]],
    angle: str,
    has_reference: bool,
) -> str:
    """Two panels: the product on the left, the product doing its job on the right.

    The poster layout answers "what is this?" — a cut-out, a headline and a row of
    feature labels. That is a catalogue page, and it is what every creative looked
    like. A shop owner scrolling past does not need the object identified; they
    need to see their own counter, their own customer, their own working day.

    A full-bleed usage photograph went too far the other way: it showed the
    situation beautifully and left the buyer squinting at a device half-hidden
    behind a hand. The split gives each question its own half — the left panel is
    "what you get", clean and unambiguous; the right is "what it does for you".
    Both are needed, and neither has to compromise for the other.

    All the copy lives in the left panel with the product, so the usage photograph
    stays completely clean.

    Everything factual still comes from the catalogue: the setting from the
    product's CATEGORY where the store has fixed one (see _CATEGORY_SCENES) and
    otherwise from use_cases, the audience from industries, the callouts from
    key_benefits and the real product_specifications rows. Nothing here invents a
    claim, and the product itself is held to the same reference rule as every
    other layout — a scene is no licence to redraw the hardware.
    """
    first = items[0] if items else {}
    name = str(first.get("name") or spec.get("product") or "").strip()
    headline = str(spec.get("headline") or "").strip()
    subheadline = str(spec.get("subheadline") or "").strip()
    cta = str(spec.get("cta") or "").strip()
    style_notes = str(spec.get("style_notes") or "").strip()
    scene, audience = _scene_brief(spec, items)

    parts = [
        _SPLIT_PANEL_OPENING,
        _PANEL_WORDS_ARE_NOT_COPY,
        "The left panel, about 40% of the width: a designed product panel, not a "
        "product dropped on a flat colour field. Build a considered background in "
        "the brand colours — a deep rich gradient with a soft radial glow behind "
        "the product so it lifts off the surface, plus restrained geometric "
        "accents: a large soft arc or concentric rings echoing the product's "
        "shape, a faint grid or subtle texture, and one thin gold accent line. "
        "Light the product like premium studio product photography — a key light, "
        "a rim light along one edge to separate it from the background, and a soft "
        "reflection or contact shadow beneath. It should look like the hero panel "
        "of a well-made brand advertisement. Keep it uncluttered and keep the "
        "product unmistakably dominant: no people, no environment, and nothing "
        "decorative crossing in front of the product.",
        "The right panel, the remaining 60%: a photorealistic scene of that same "
        "product actually being USED, edge to edge, full bleed. This is the 'what "
        "it does for you' side.",
        "The same physical product appears in both panels and must be identical in "
        "both — same model, same colour, same details.",
    ]

    bits = [f'The product is "{name}"']
    if first.get("brand"):
        bits.append(f'brand "{str(first["brand"]).strip()}"')
    if first.get("model"):
        bits.append(f'model "{str(first["model"]).strip()}"')
    parts.append(" · ".join(bits) + ".")

    # The situations the catalogue says this product is for. Given as the list the
    # frame must plausibly depict, never as text to render.
    situations = _clean_lines(first.get("use_cases"), 6, width=40)
    trades = _clean_lines(first.get("industries"), 4, width=40)

    # The category wins. It is a statement about who the store sells this to,
    # which is a steadier fact than a per-product use_cases list, and an agent
    # that wrote the wrong setting is exactly what this is here to correct.
    fixed = _category_scene(items)
    if fixed:
        parts.append(fixed)
        if scene:
            parts.append(
                f"Within that CSP counter setting, the specific moment to show: "
                f"{scene.rstrip('.')}. If that conflicts with a CSP shop, the CSP "
                "shop wins and the moment is adapted to it."
            )
    elif scene:
        parts.append(f"The right panel's setting: {scene}.")
    elif situations:
        parts.append(
            "The right panel's setting is not specified, so choose it: this "
            "product is really used for " + ", ".join(situations)
            + ". Pick the single most visually specific of those and build that "
            "whole panel around that one moment."
        )

    if fixed:
        # Its audience is settled by the same fact; industries would only muddy it
        # (this category's products list "Transportation", "Logistics", "Retail").
        parts.append(
            "The people in the right panel: the CSP operator and the customer "
            "being served."
        )
    elif audience:
        parts.append(f"The people in the right panel: {audience}.")
    elif trades:
        # `industries` is not reliably the cast. For trade hardware it names the
        # user ("Banking and financial services" → the CSP operator); for a
        # consumer product it names the SALES CHANNEL ("Mobile accessories",
        # "wholesale distribution"), and nobody in the photograph works there.
        # So it is given as market context and the cast is taken from the
        # situation, which is true either way.
        parts.append(
            "This product sells into " + ", ".join(trades)
            + " — that is the market, not necessarily who is in the picture. Cast "
            "whoever would really be holding it in the situation above, and dress "
            "and equip them for it."
        )
    parts.append(
        "Show them mid-task: hands on the product, actually doing the thing it is "
        "for, at the moment it is useful. Some products are not held while in use "
        "— a mounted camera, a fixed display — and for those show the person in "
        "the moment the product serves them instead, with the product clearly "
        "present and working in the frame."
    )

    if situations:
        parts.append(
            "That panel must plainly read as one of those situations to someone "
            "who lives it: the location, the props and what the person is doing "
            "all have to fit. Do not render any of those words as text."
        )
    if angle:
        parts.append(f"The moment to capture: {angle.rstrip('.')}.")

    parts.append(_SCENE_RULE)

    parts.append(
        "In the right panel the product must still be findable at a glance: "
        "sharply focused and unobstructed, and large enough that someone scrolling "
        "can see what is being advertised. The environment supports it, never "
        "hides it."
    )
    if has_reference:
        # Both compositing rules, scoped — the left panel wants the clean cut-out,
        # the right wants the device sitting physically in the room. Sending only
        # one of them makes the other panel wrong.
        parts.append(_REFERENCE_FIDELITY)
        parts.append(
            "In the LEFT panel the product is cut out onto the clean background: "
            "relit, rescaled and slightly rotated if needed, nothing more. "
            "In the RIGHT panel it must sit physically IN the scene instead — "
            "mounted or resting where it really would be, lit by that place's own "
            "light, casting a correct contact shadow, at a believable size. Its "
            "identity is fixed by the photographs in both panels; only lighting, "
            "angle and scale may change."
        )

    # All the copy lives in the left panel, with the product. That keeps the usage
    # photograph completely clean — text over a scene competes with the thing the
    # scene is there to show, and it is also where overlay text was landing on top
    # of a face.
    overlay: List[str] = []
    if headline:
        overlay.append(f'a headline reading exactly "{headline}"')
    if subheadline:
        overlay.append(f'one supporting line reading exactly "{subheadline}"')

    # 34, matching the spec labels below. At 24 the catalogue's own key_benefits
    # came back chopped — "High-sensitivity GPS", "Accurate real-time", "Fast
    # satellite" — which reads as a rendering fault rather than as short labels.
    # The left panel is a full column, so it has the width.
    callouts = _clean_lines(spec.get("features"), 3, width=34)
    if not callouts:
        callouts = _clean_lines(first.get("key_benefits"), 3, width=34)
    # 34, not 30: the V380 camera's "Camera Design: Dual Lens Camera" is 31
    # characters, so a 30 limit dropped the product's single biggest
    # differentiator and promoted "Live View: Supported" in its place. The left
    # panel is a column of its own, so it has room for the extra few characters.
    specs = _spec_lines(first, 3, width=34)
    # Real specification rows are the more concrete of the two, so they lead when
    # both exist — "Print Speed: 90mm/sec" outranks "Fast Printing".
    labels = specs or callouts
    if labels:
        overlay.append(
            f"a row of exactly {len(labels)} short labels, verbatim: "
            + "; ".join(f'"{l}"' for l in labels)
        )
    if cta:
        overlay.append(f'a small call-to-action reading exactly "{cta}"')

    if overlay:
        parts.append(
            "ALL of the text goes in the LEFT panel, stacked below the product, "
            "on that panel's own clean background: "
            + "; ".join(overlay)
            + ". The RIGHT panel carries NO text of any kind — no headline, no "
            "labels, no logo, nothing over the photograph."
        )

    parts.append(_BRAND_STYLE)
    if style_notes:
        parts.append(f"Art direction from the client: {style_notes}.")
    parts.append(_SCENE_TEXT_RULE)
    if overlay:
        parts.append(_OVERLAY_TEXT_RULE)
    parts.append(_SPLIT_PANEL_FINISH)
    return " ".join(parts)


def _duo_situations(
    items: List[Dict[str, Any]],
) -> Tuple[List[str], List[List[str]]]:
    """The situations a pair shares, and each product's own list.

    A pair only photographs honestly somewhere both of them really belong. Where
    the catalogue's use_cases overlap, that overlap IS the scene and there is
    nothing to decide. Where they do not, both lists are handed over and the frame
    is anchored on the first product — because the alternative is inventing a
    shared use, which puts a product somewhere the store cannot claim it is used.
    """
    per_product = [_clean_lines(item.get("use_cases"), 6, width=40) for item in items]
    if not all(per_product):
        return [], per_product

    common = set.intersection(*({s.lower() for s in lst} for lst in per_product))
    shared = [s for s in per_product[0] if s.lower() in common]
    return shared, per_product


def _build_duo_scene_prompt(
    spec: Dict[str, Any],
    items: List[Dict[str, Any]],
    angle: str,
    has_reference: bool,
) -> str:
    """The scene layout for two products: one photograph, both of them in focus.

    Two products used to be corrected to the poster layout — stacked panels and a
    feature list each. That is the right answer for three and the wrong one for
    two, because a pair is usually sold as a pair precisely BECAUSE it is used as
    a pair: the thermal printer and the fingerprint scanner sit on the same CSP
    counter, in the same transaction, in front of the same customer. A poster says
    the store sells both. Only a photograph says they work together, which is the
    thing the pair is being advertised for.

    The grammar is the single-product scene's, deliberately: the left panel is
    "what you get" — now both products, stacked and cut out — and the right is
    "what they do for you", one place, one moment, both present and both working.

    Two products in one frame bring two failure modes one product does not, so
    both are written against by name:

      • the model merging them into a single hybrid device, or giving one the
        other's ports, colour or branding — the pair is then a picture of a
        product the store does not sell;
      • the shallow depth of field _SCENE_RULE asks for throwing one of them
        soft. Two products in focus is the whole point of this layout; a pair
        where one is a blurred shape behind a shoulder is a single-product
        creative with a prop in it.
    """
    first, second = items[0], items[1]
    headline = str(spec.get("headline") or "").strip()
    subheadline = str(spec.get("subheadline") or "").strip()
    cta = str(spec.get("cta") or "").strip()
    style_notes = str(spec.get("style_notes") or "").strip()
    scene, audience = _scene_brief(spec, items)

    parts = [
        _SPLIT_PANEL_OPENING,
        _PANEL_WORDS_ARE_NOT_COPY,
        "The left panel, about 40% of the width: a designed product panel "
        "carrying BOTH products, one above the other, each cut out cleanly and "
        "each unmistakably itself. Build a considered background in the brand "
        "colours — a deep rich gradient with a soft radial glow behind them so "
        "they lift off the surface, plus restrained geometric accents: a large "
        "soft arc or concentric rings, a faint grid or subtle texture, and one "
        "thin gold accent line. Light both like premium studio product "
        "photography, each with its own rim light and a soft reflection or "
        "contact shadow beneath it. Neither product may overlap, hide or crowd "
        "the other: give them equal visual weight, and show each at its true "
        "size relative to the other rather than scaling the smaller one up to "
        "match. No people, no environment, nothing decorative crossing in front "
        "of either product.",
        "The right panel, the remaining 60%: one photorealistic scene, edge to "
        "edge and full bleed, in which BOTH of those same products are present "
        "and actually being USED — one place, one moment, one photograph. This "
        "is the 'what they do for you' side.",
        "The same two physical products appear in both panels and must be "
        "identical in both — same models, same colours, same details.",
    ]

    for position, item in (("first", first), ("second", second)):
        name = str(item.get("name") or "").strip()
        bits = [f'The {position} product is "{name}"']
        if item.get("brand"):
            bits.append(f'brand "{str(item["brand"]).strip()}"')
        if item.get("model"):
            bits.append(f'model "{str(item["model"]).strip()}"')
        parts.append(" · ".join(bits) + ".")

    # The single most important rule of this layout. Handed two products and one
    # canvas, an image model's cheapest move is to average them.
    parts.append(
        "These are two DIFFERENT products, not two views of one. Keep their "
        "identities completely separate: never merge them into a single hybrid "
        "device, never give one the other's shape, colour, ports, buttons or "
        "printed branding, and never show either of them twice anywhere in the "
        "creative. Exactly two products appear in each panel — no more, no fewer."
    )

    shared, per_product = _duo_situations(items)
    trades = _clean_lines(
        [t for item in items for t in (item.get("industries") or [])], 4, width=40
    )

    # The category still wins, and it decides for the pair: two products from a
    # category the store sells to one buyer are used by that buyer, together.
    fixed = _category_scene(items)
    if fixed:
        parts.append(fixed)
        # _CSP_SCENE is written for one product ("Do NOT place THIS PRODUCT…"), so
        # a pair needs telling that the rule covers both of them rather than the
        # one it happens to be reading about.
        parts.append(
            "Both of the products above belong at that same counter: photograph "
            "the pair there together, in one frame."
        )
        if scene:
            parts.append(
                f"Within that CSP counter setting, the specific moment to show: "
                f"{scene.rstrip('.')}. If that conflicts with a CSP shop, the CSP "
                "shop wins and the moment is adapted to it."
            )
    elif scene:
        parts.append(f"The right panel's setting: {scene}.")
    elif shared:
        parts.append(
            "The right panel's setting is not specified, so choose it: both of "
            "these products are really used for " + ", ".join(shared)
            + ". Pick the single most visually specific of those and build the "
            "whole panel around that one moment, with both products in it."
        )
    elif any(per_product):
        # No overlap to lean on. Anchor on the first and let the second take the
        # place it would really occupy there — better an honest corner of the
        # frame than a use case the catalogue never claimed.
        written = [
            f'"{item.get("name") or ""}" is used for ' + ", ".join(uses)
            for item, uses in zip(items, per_product) if uses
        ]
        parts.append(
            "The right panel's setting is not specified, so choose it: "
            + "; ".join(written)
            + ". Build the panel around the first product's most visually "
            "specific situation, then place the second where it would genuinely "
            "be in that same place — on the same counter, on a shelf inside the "
            "same frame, or in the other hand of the person using it. Do not "
            "invent a use that those lists do not support."
        )

    if fixed:
        parts.append(
            "The people in the right panel: the CSP operator and the customer "
            "being served."
        )
    elif audience:
        parts.append(f"The people in the right panel: {audience}.")
    elif trades:
        parts.append(
            "These products sell into " + ", ".join(trades)
            + " — that is the market, not necessarily who is in the picture. Cast "
            "whoever would really be holding them in the situation above, and "
            "dress and equip them for it."
        )

    # Two products laid side by side on a counter is a product photograph with a
    # location behind it. Giving each one a job is what makes it a scene.
    parts.append(
        "Give each product its own job in that moment rather than lining them up "
        "for the camera: typically one is in the person's hands being used right "
        "now, and the other is where it really sits and works — on the counter, "
        "mounted, plugged in, on the shelf behind. They must read as two things "
        "that belong in that place together, doing their parts of the same task, "
        "not as two products arranged for a photograph."
    )

    if shared:
        parts.append(
            "That panel must plainly read as one of those situations to someone "
            "who lives it: the location, the props and what the person is doing "
            "all have to fit. Do not render any of those words as text."
        )
    if angle:
        parts.append(f"The moment to capture: {angle.rstrip('.')}.")

    parts.append(_SCENE_RULE)

    # Stated after _SCENE_RULE, which asks for a fast prime and a background that
    # falls away — correct for one hero, and the exact instruction that would put
    # the second product out of focus.
    parts.append(
        "BOTH products are the subject of this photograph, so BOTH must be "
        "sharply in focus and fully visible. Place them at close enough to the "
        "same distance from the camera that one plane of focus holds them both, "
        "and let only the background fall away. Neither may be blurred, cropped "
        "at the frame edge, turned away from the camera, or hidden behind a hand, "
        "an arm or a person, and each must be large enough that someone scrolling "
        "can tell what it is."
    )

    if has_reference:
        parts.append(_REFERENCE_FIDELITY)
        parts.append(
            "In the LEFT panel both products are cut out onto the clean "
            "background: relit, rescaled and slightly rotated if needed, nothing "
            "more. In the RIGHT panel they must sit physically IN the scene "
            "instead — mounted or resting where they really would be, lit by that "
            "place's own light, casting correct contact shadows, at believable "
            "sizes. Their identities are fixed by the photographs in both panels; "
            "only lighting, angle and scale may change."
        )
        # The executor sends up to three angles per product, first product first.
        # Without this the model treats six photographs as six views of one thing.
        parts.append(
            "The attached photographs are grouped by product in the order the "
            f'products are named above: the first group is "{first.get("name") or ""}" '
            f'and the group after it is "{second.get("name") or ""}". Match each '
            "product to its own photographs, and never carry a detail from one "
            "group into the other."
        )

    # All copy in the left panel, as with one product — but here each product's
    # name has to be rendered too. A two-product creative whose products are not
    # named leaves the viewer to guess which is which, and the pair is the point.
    overlay: List[str] = []
    if headline:
        overlay.append(f'a headline reading exactly "{headline}"')
    if subheadline:
        overlay.append(f'one supporting line reading exactly "{subheadline}"')

    for position, item in (("first", first), ("second", second)):
        name = _display_name(item)
        if not name:
            continue
        # Two each, not three: the column now carries two product blocks, and a
        # label that does not fit comes back clipped, which reads as a bug.
        callouts = _clean_lines(item.get("features"), 2, width=30)
        if not callouts:
            callouts = _clean_lines(item.get("key_benefits"), 2, width=30)
        labels = _spec_lines(item, 2, width=30) or callouts
        entry = (
            f'the {position} product\'s name, set with its own photograph so it '
            f'is unambiguous which name belongs to which product, reading exactly '
            f'"{name}" and never its longer catalogue title'
        )
        if labels:
            entry += (
                f", and directly beneath it exactly {len(labels)} short labels, "
                "verbatim: " + "; ".join(f'"{l}"' for l in labels)
            )
        overlay.append(entry)

    if cta:
        overlay.append(f'a small call-to-action reading exactly "{cta}"')

    if overlay:
        parts.append(
            "ALL of the text goes in the LEFT panel, on that panel's own clean "
            "background: "
            + "; ".join(overlay)
            + ". The RIGHT panel carries NO text of any kind — no headline, no "
            "labels, no product names, nothing over the photograph."
        )

    parts.append(_BRAND_STYLE)
    if style_notes:
        parts.append(f"Art direction from the client: {style_notes}.")
    parts.append(_SCENE_TEXT_RULE)
    if overlay:
        parts.append(_OVERLAY_TEXT_RULE)
    parts.append(_SPLIT_PANEL_FINISH)
    return " ".join(parts)


def generate(
    spec: Dict[str, Any],
    *,
    creative_id: str,
    work_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate one image. Guards the wallet BEFORE spending and records after.

    Returns {url, path, model, prompt}. Raises ImageError on anything the admin
    needs to see.
    """
    if not config.OPENROUTER_API_KEY:
        raise ImageError("OPENROUTER_API_KEY is not set on the server.")

    # Same contract as the reels pipeline: guard immediately before the billable
    # call, never at the top of a long function where state could have changed.
    try:
        wallet.guard(config.AGENT_CONTENT)
    except wallet.WalletHalted as exc:
        raise ImageError(str(exc), transient=True) from exc

    model = str(spec.get("model") or config.DEFAULT_IMAGE_MODEL)
    prompt = build_prompt(spec)

    # Several angles of the real product, not one. A single photo leaves the far
    # side of the hardware to the model's imagination, which is where invented
    # ports, extra lenses and wrong button counts come from.
    references = spec.get("reference_image_urls")
    if not references:
        single = spec.get("reference_image_url")
        references = [single] if single else []
    references = [str(url) for url in references if url]

    # Drop what the API cannot fetch rather than letting it 400 the whole call.
    # Losing one angle costs a little fidelity; losing the request costs the
    # creative. Logged, because a product whose photographs ALL get dropped
    # silently goes back to being rendered from its name.
    usable = [url for url in references if _fetchable(url)]
    if len(usable) != len(references):
        dropped = [url for url in references if url not in usable]
        logger.warning(
            "marketing: %d reference image(s) not fetchable by the image API and "
            "were skipped for %s: %s",
            len(dropped), creative_id, ", ".join(dropped[:3]),
        )
        if not usable:
            logger.warning(
                "marketing: creative %s has NO usable reference photograph — the "
                "render will be drawn from the product name alone", creative_id,
            )
    references = usable[:MAX_REFERENCE_IMAGES]

    content: Any = prompt
    if references:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": url}} for url in references
        ]

    try:
        resp = requests.post(
            f"{config.OPENROUTER_BASE_URL}{config.CHAT_ENDPOINT}",
            headers={
                "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "modalities": ["image", "text"],
            },
            timeout=config.HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise ImageError(f"could not reach OpenRouter ({exc})", transient=True) from exc

    if resp.status_code == 429:
        raise ImageError("OpenRouter rate-limited the image request; it will retry.",
                         transient=True)
    if resp.status_code >= 400:
        raise ImageError(f"OpenRouter returned HTTP {resp.status_code}: {resp.text[:300]}")

    try:
        body = resp.json()
    except ValueError as exc:
        raise ImageError("OpenRouter sent a non-JSON response") from exc

    usage = body.get("usage") or {}
    # Record whatever it cost even if the image itself turns out unusable — the
    # money left regardless, and a silent gap here is exactly what made the old
    # chat-side accounting untrustworthy.
    wallet.record(
        agent=config.AGENT_CONTENT,
        kind="image",
        model=model,
        work_id=work_id,
        cost_usd=float(usage.get("cost") or 0) or _estimate_cost(usage),
        tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0),
    )

    images = _extract_images(body)
    if not images:
        raise ImageError(
            f"{model} returned no image. It may not support image output — pick an "
            "image-capable model in the Content Creator's settings."
        )

    value, is_data_uri = images[0]
    path = _materialise(value, is_data_uri, creative_id)
    logger.info("marketing: generated creative image %s (%s)", path.name, model)
    return {
        "url": public_url(path),
        "path": str(path),
        "model": model,
        "prompt": prompt,
    }


def _estimate_cost(usage: dict) -> float:
    """Fallback when OpenRouter does not report a cost for the image call.

    Flat per image, NOT per token. This used to price the call at the ordinary
    text rate — 3446 tokens × $0.90/M — which came to $0.003 against a real
    $0.144: forty-six times under. The image is the output here, and it bills as
    one, so a token count is simply the wrong unit. Under-counting it in the
    ledger is the dangerous direction: the wallet ceiling is what stops a runaway
    agent, and a ceiling fed 2% of the true spend does not stop anything.

    `usage` is still accepted so the signature matches the text path and so a
    future model that genuinely bills per token can be handled here.
    """
    return config.IMAGE_COST_USD
