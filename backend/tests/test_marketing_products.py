"""
tests/test_marketing_products.py
────────────────────────────────
FULLY LOCAL checks on product selection and the two production defects it sits
on top of. No DB, no network, no LLM.

Every case here is a bug that actually reached production, not a hypothetical:

  1. DEAD MODEL SLUG. All four agents were pinned to nousresearch/hermes-4-*,
     which no OpenRouter provider will route a tool call to. Every single agent
     run died with 404 "No endpoints found that support tool use" before its
     first hop, so the whole suite looked broken from the UI.

     Fixing the seed in config.py was not enough on its own: _clamp() writes the
     fully-resolved config back on every save, so three of the four agents held
     an *explicit* dead slug and would never have picked up a new default. The
     fall-forward map is what actually rescues them.

  2. ARGUMENTS SWALLOWED BY THE APPROVAL GATE. An agent on 'auto' calls a tool
     that writes its fields flat. An agent on 'approve' never reaches the tool —
     the gate stores {"tool": …, "arguments": {…}} instead. Executors only ever
     read the flat shape, so every creative, post and campaign that went through
     an approval arrived with its product, caption and format missing and
     generated against empty strings.

     This is the default path for three of the four agents, so it would have hit
     the very first creative anyone approved.

  3. SELECTION IS A NARROWING. When an admin picks products, the agent must work
     on those and not "helpfully" widen the set, and the order picked must
     survive — the first pick is the one to lead with.

Run:  backend$ python3 tests/test_marketing_products.py
"""

import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASS, FAIL = 0, []


def check(name: str, cond: bool, detail: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


# ── Stub brain_db (agents.py reads its config through it) ─────────────────────
_config: dict = {}
_version = [0]

stub = types.ModuleType("services.brain_db")
stub.ensure_schema = lambda: True
stub.is_available = lambda: True
stub.current_version = lambda: _version[0]
stub.bump_version = lambda: (_version.__setitem__(0, _version[0] + 1), _version[0])[1]
stub.get_config = lambda k, d="": _config.get(k, d)


def _set_config(k, v, bump=True):
    _config[k] = v
    if bump:
        stub.bump_version()
    return True


stub.set_config = _set_config
stub.get_json = lambda k, default=None: (
    json.loads(_config[k]) if k in _config else default
)
stub.set_json = lambda k, v, bump=True: _set_config(k, json.dumps(v), bump)
sys.modules["services.brain_db"] = stub

# ── Stub the DB layer products.py imports ─────────────────────────────────────
db_stub = types.ModuleType("database")
db_stub.SessionLocal = lambda: None
sys.modules["database"] = db_stub

from services.marketing import agents, config as mcfg  # noqa: E402
from services.marketing import executors, products, store  # noqa: E402


def run():
    print("── The dead-model outage (agents could not call a single tool) ──")

    check("the shipped default is no longer a hermes-4 slug",
          "hermes" not in mcfg.DEFAULT_AGENT_MODEL.lower(),
          mcfg.DEFAULT_AGENT_MODEL)
    check("…and neither is the light default",
          "hermes" not in mcfg.DEFAULT_LIGHT_MODEL.lower(),
          mcfg.DEFAULT_LIGHT_MODEL)

    # This is the case a config.py-only fix misses entirely.
    _config.clear()
    stub.set_json("mkt_agents", {
        "content": {"model": "nousresearch/hermes-4-405b", "autonomy": "approve",
                    "enabled": True},
        "social": {"model": "nousresearch/hermes-4-70b", "autonomy": "approve",
                   "enabled": True},
    })
    agents._invalidate()

    check("a STORED dead slug is walked forward, not honoured",
          agents.model_for("content") == mcfg.DEFAULT_AGENT_MODEL,
          agents.model_for("content"))
    check("…the light agent lands on the light default, not the big one",
          agents.model_for("social") == mcfg.DEFAULT_LIGHT_MODEL,
          agents.model_for("social"))
    check("an agent that was never customised also comes up healthy",
          "hermes" not in agents.model_for("manager").lower(),
          agents.model_for("manager"))
    check("a model the admin deliberately chose is left alone",
          agents._clamp("content", {"model": "openai/gpt-4.1"})["model"]
          == "openai/gpt-4.1")

    print("\n── Arguments swallowed by the approval gate ──")

    # Exactly what tools/__init__._queue_for_approval writes.
    gated = {"id": "w1", "kind": "creative", "payload": {
        "tool": "create_creative",
        "requested_by": "agent",
        "arguments": {"product": "DaSh Projector", "product_id": 42,
                      "format": "video", "angle": "big screen anywhere"},
    }}
    flat = executors.effective_payload(gated)

    check("the product survives an approval",
          flat.get("product") == "DaSh Projector", str(flat.get("product")))
    check("the product_id survives an approval",
          flat.get("product_id") == 42, str(flat.get("product_id")))
    check("format survives — an approved VIDEO must not render as an image",
          flat.get("format") == "video", str(flat.get("format")))
    check("outer keys are still readable",
          flat.get("tool") == "create_creative")

    # The 'auto' path must be untouched by the flattening.
    direct = {"id": "w2", "kind": "creative",
              "payload": {"product": "Note Counter", "format": "image"}}
    check("a non-gated row passes through unchanged",
          executors.effective_payload(direct) == direct["payload"])

    check("a row with no payload at all does not explode",
          executors.effective_payload({"id": "w3"}) == {})
    check("a malformed 'arguments' is ignored rather than crashing",
          executors.effective_payload(
              {"id": "w4", "payload": {"arguments": "not-a-dict", "product": "X"}}
          ).get("product") == "X")

    print("\n── Selecting products is a narrowing decision ──")

    picked = [
        {"product_id": 7, "name": "Mix 2000", "model": "M2000", "brand": "mTm",
         "short_description": "Counts mixed notes", "price_inr": 24500.0,
         "warranty_months": "12 months",
         "key_benefits": ["Counts Mixed Notes", "Fake Note Detection"],
         "use_cases": ["Retail Counters", "Bank Branches"],
         "compatible_with": ["Indian Currency"],
         "certifications": ["RBI Compliant"],
         "specifications": [{"key": "Speed", "value": "1000 notes/min"},
                            {"key": "Display", "value": "LED"}],
         "images": ["https://mtm-store.com/product_images/a.png",
                    "https://mtm-store.com/product_images/b.png"],
         "image_url": "https://mtm-store.com/product_images/a.png"},
        {"product_id": 9, "name": "Finger Scanner", "model": "FS1", "brand": "mTm",
         "short_description": None, "price_inr": None,
         "images": [], "image_url": ""},
    ]
    block = products.as_context_block(picked)

    check("the block tells the agent not to substitute or add products",
          "do not substitute" in block.lower() and "add" in block.lower())
    check("every picked product is named",
          "Mix 2000" in block and "Finger Scanner" in block)
    check("ids are carried so create_creative can pass them back",
          "[id 7]" in block and "[id 9]" in block)
    check("key benefits reach the agent — this is what it writes callouts from",
          "Fake Note Detection" in block)
    check("use cases reach it, for the bottom benefit strip",
          "Retail Counters" in block)
    check("real specifications reach it",
          "Speed: 1000 notes/min" in block, block)
    check("compatibility and certifications reach it",
          "Indian Currency" in block and "RBI Compliant" in block)
    check("warranty reaches it", "12 months" in block)
    check("it is told the catalogue is the ONLY source of claims",
          "ONLY source" in block)
    check("a real price is rendered as rupees…",
          "₹24,500" in block, block)
    check("…but explicitly marked caption-only, never for the creative",
          "never on the creative" in block)
    check("a missing price prints no price line at all, not ₹0",
          "₹0" not in block)
    check("the agent is told to pass product_ids back",
          "product_ids" in block)
    check("no selection produces no context at all (not an empty instruction)",
          products.as_context_block([]) == "")

    print("\n── The catalogue's JSON columns are not plain JSON ──")

    # Every one of these shapes is present in the live products table.
    check("a real list parses", products._parse_list(["A", "B"]) == ["A", "B"])
    check("a JSON string parses", products._parse_list('["A","B"]') == ["A", "B"])
    check("a DOUBLE-encoded JSON string parses — most rows are stored this way",
          products._parse_list('"[\\"A\\",\\"B\\"]"') == ["A", "B"])
    check('the empty-list string "[]" yields [], not a truthy string',
          products._parse_list('"[]"') == [] and products._parse_list("[]") == [])
    check("NULL yields []", products._parse_list(None) == [])
    check("unparseable junk yields [] rather than raising",
          products._parse_list("{not json") == [])
    check("blank entries are dropped", products._parse_list('["A","  ","B"]') == ["A", "B"])

    print("\n── Building the creative spec from the catalogue ──")

    # detail / find_one are the only DB touchers; stub them to prove the ordering
    # of preference rather than the SQL.
    by_id = {7: picked[0], 9: picked[1]}
    products.detail = lambda ids: [by_id[i] for i in ids if i in by_id]
    products.find_one = lambda ref: (
        picked[0] if ref == "Mix 2000" else picked[1] if ref == "Finger Scanner" else None
    )

    spec7 = executors._creative_spec({"product_ids": [7], "product": "anything"})
    check("product_ids resolves the full catalogue record",
          spec7["products"][0]["name"] == "Mix 2000")
    check("…including the key_benefits the callouts are written from",
          "Fake Note Detection" in spec7["products"][0]["key_benefits"])
    check("every photograph on file becomes a reference, not just the first",
          spec7["reference_image_urls"] == picked[0]["images"],
          str(spec7["reference_image_urls"]))

    check("the legacy single product_id shape still resolves",
          executors._creative_spec({"product_id": 7})["products"][0]["name"] == "Mix 2000")
    check("an id beats the free-text name when both are present",
          executors._creative_spec(
              {"product_id": 7, "product": "Finger Scanner"}
          )["products"][0]["name"] == "Mix 2000")
    check("without an id, the product NAME is matched back to the catalogue",
          executors._creative_spec({"product": "Mix 2000"})["products"][0]["name"]
          == "Mix 2000")
    check("a matched product with no photo yields no references, and still renders",
          executors._creative_spec({"product": "Finger Scanner"})["reference_image_urls"] == []
          and executors._creative_spec({"product": "Finger Scanner"})["products"])
    check("an unmatched product still renders from the agent's own copy",
          executors._creative_spec(
              {"product": "Nonexistent Thing"}
          )["products"][0]["name"] == "Nonexistent Thing")

    two_spec = executors._creative_spec({
        "product_ids": [7, 9],
        "features_by_product": [["A one"], ["B one"]],
    })
    check("two ids resolve to two products in one creative",
          len(two_spec["products"]) == 2)
    check("per-product copy lands on the right product, positionally",
          two_spec["products"][0]["features"] == ["A one"]
          and two_spec["products"][1]["features"] == ["B one"])
    check("references are collected across both products",
          two_spec["reference_image_urls"] == picked[0]["images"])
    check("a third product is refused — panels stop being readable",
          len(executors._creative_spec({"product_ids": [7, 9, 7]})["products"]) == 2)
    check("duplicate ids are collapsed",
          executors._creative_spec({"product_ids": [7, 7]})["products"][0]["name"]
          == "Mix 2000"
          and len(executors._creative_spec({"product_ids": [7, 7]})["products"]) == 1)
    check("an explicitly supplied reference overrides the catalogue's",
          executors._creative_spec(
              {"product_ids": [7], "reference_image_urls": ["https://x/y.png"]}
          )["reference_image_urls"] == ["https://x/y.png"])

    print("\n── The creative must be a designed graphic, not a bare photo ──")

    from services.marketing import images
    from services.marketing.images import build_prompt

    def _clean_lines_probe():
        # A real key_benefits list: long entries first, short ones further down.
        # The short ones should win rather than the long ones being chopped.
        return images._clean_lines(
            ["An Extremely Long Benefit Label That Will Not Fit At All",
             "Short One", "Another Overly Long Benefit Label Here", "Short Two",
             "Short Three"],
            3, width=16,
        )

    spec = {
        "products": [{
            "name": "DaSh Extension Cable", "brand": "DaSh", "model": "EXT-5M",
            "short_description": "SMA male to female RF extension for GPS antennas.",
            "key_benefits": ["Stable Signal", "Durable Build"],
            "use_cases": ["GPS Antennas", "Rooftop Mounts"],
            "compatible_with": ["DaSh Antenna", "Raivens Antenna"],
        }],
        "product_price_inr": 499.0,
        "headline": "Extend Your Antenna",
        "subheadline": "5M and 10M lengths",
        "features": ["Stable Signal", "Durable Build"],
        "cta": "Order Now", "style_notes": "green and white",
        "reference_image_urls": ["https://mtm-store.com/product_images/a.png"],
        # Explicit: 'scene' is the default now, and this block is about the
        # spec-forward poster.
        "layout": "poster",
    }
    poster = build_prompt(spec)

    # The exact line that produced the bare product shot the team was shown.
    check("the poster prompt does NOT forbid text",
          "No text, no words, no letters" not in poster)
    check("the headline is passed through for rendering",
          '"Extend Your Antenna"' in poster)
    check("the subheadline is rendered too",
          '"5M and 10M lengths"' in poster)
    check("feature labels become icon callouts",
          '"Stable Signal"' in poster and '"Durable Build"' in poster)
    check("NO price is ever rendered on the creative",
          "₹" not in poster and "499" not in poster, poster)
    check("…and the model is told so explicitly",
          "Never render a price" in poster)
    check("the CTA is rendered", '"Order Now"' in poster)
    check("compatibility comes from the catalogue, not the agent",
          '"Raivens Antenna"' in poster)
    check("use cases become the bottom benefit strip",
          '"Rooftop Mounts"' in poster)
    check("the admin's art direction reaches the image model",
          "green and white" in poster)
    check("the reference photo still anchors the product",
          "Do not redesign, restyle, simplify, embellish or invent" in poster)
    check("it asks for a finished graphic, not a photograph",
          "not a bare product photo" in poster)
    check("and forbids inventing copy — the claims must stay true",
          "do not invent any other text" in poster.lower())

    # Without explicit features the catalogue's own key_benefits are used, and
    # failing that the description — never the model's imagination.
    no_agent_copy = {k: v for k, v in spec.items() if k != "features"}
    from_benefits = build_prompt(no_agent_copy)
    check("with no agent feature list, the catalogue's key_benefits are used",
          '"Stable Signal"' in from_benefits)

    bare = build_prompt({"layout": "poster", "products": [
        {"name": "X", "short_description": "SMA male to female RF extension."}]})
    check("with neither, the real description is the source material",
          "invent nothing" in bare and "SMA male to female" in bare)
    check("…but the description is marked reference-only, never to be typeset",
          "do NOT render its sentences anywhere on the creative" in bare)

    print("\n── Two products become ONE creative, not two ──")

    two = build_prompt({
        "headline": "DaSh Camera Series",
        "layout": "poster",
        "products": [
            {"name": "V380 Pro WiFi Camera", "brand": "DaSh",
             "features": ["Night Vision", "Two-Way Audio"]},
            {"name": "V380 Pro Dual Lens", "brand": "DaSh",
             "features": ["Dual Lens View", "Wider Coverage"]},
        ],
        "reference_image_urls": ["https://x/1.png", "https://x/2.png",
                                 "https://x/3.png", "https://x/4.png"],
    })
    check("both products are named in one prompt",
          "V380 Pro WiFi Camera" in two and "V380 Pro Dual Lens" in two)
    check("each gets its own panel, not two separate creatives",
          "own clearly separated panel" in two and "2 products together" in two)
    check("they are labelled Product 1 / Product 2 so photos map to panels",
          "Product 1" in two and "Product 2" in two)
    check("each product keeps its OWN feature callouts",
          '"Night Vision"' in two and '"Dual Lens View"' in two)
    check("the model is warned not to blend one product into the other",
          "do not blend features of one product into another" in two)
    check("one shared headline, not one per product",
          two.count("Main headline") == 1)

    print("\n── Reference photographs: the anti-hallucination rule ──")

    check("the rule names the specific things models invent",
          all(word in poster for word in
              ("exact shape", "ports", "printed branding")))
    check("only relight/rescale/cut-out is permitted",
          "Do not redesign, restyle, simplify, embellish or invent" in poster)
    check("the retail box in catalogue photos is excluded from the creative",
          "exclude the retail box" in poster)
    check("…unless the product IS the accessory",
          "unless the product being advertised is itself a cable" in poster)
    check("no reference photos → the rule is not claimed",
          "attached photographs are the REAL products"
          not in build_prompt({"products": [{"name": "X"}]}))

    print("\n── Nothing may run off the canvas ──")

    check("a global no-clipping rule covers every element, not just callouts",
          "never let a word, line or label run off an edge" in poster.lower()
          or "never let a word, line or label run off an edge" in poster)
    check("paragraphs of description are banned from the artwork",
          "do not typeset paragraphs" in poster)

    check("a long label is trimmed on a WORD boundary, never mid-word",
          images._shorten("Stable Dual Antenna Connectivity", 24)
          == "Stable Dual Antenna", images._shorten("Stable Dual Antenna Connectivity", 24))
    check("a label that already fits is untouched",
          images._shorten("Night Vision", 24) == "Night Vision")
    check("a single over-long word still yields something renderable",
          images._shorten("Supercalifragilistic", 8) == "Supercal")
    check("trailing punctuation is not left dangling",
          images._shorten("Fast, reliable, secure delivery", 18) == "Fast, reliable")

    check("short labels are preferred over trimming longer ones",
          _clean_lines_probe() == ["Short One", "Short Two", "Short Three"])

    print("\n── The default creative shows the product BEING USED ──")

    # The Dash iSH58 creative that prompted this: a bare printer on a white
    # sweep with a fake receipt of gibberish hanging out of it. It said what the
    # object was and nothing about why a shop owner would want one. The
    # catalogue already knew the answer — use_cases led with "Bank CSP receipt
    # printing" and "Counter billing operations" — and none of it reached the
    # image model.
    printer = {
        "name": "Dash iSH58 Thermal Receipt Printer", "brand": "DaSh",
        "model": "iSH58",
        "use_cases": ["Bank CSP receipt printing", "Retail billing",
                      "Counter billing operations"],
        "industries": ["Banking and financial services", "Retail stores"],
        "key_benefits": ["Ink-free thermal printing", "Clear receipt output"],
        "specifications": [
            {"key": "Model", "value": "Dash58 Thermal Receipt Printer"},
            {"key": "USB Sand", "value": "Yes"},
            {"key": "Version", "value": "N1.2LBUQ"},
            {"key": "Print Speed", "value": "70mm/s(Max)"},
            {"key": "Interface", "value": "USB & Bluetooth"},
        ],
    }
    auto = build_prompt({
        "products": [printer], "headline": "Receipts in seconds",
        "reference_image_urls": ["https://mtm-store.com/product_images/p.png"],
    })

    check("a creative with no layout given is now a split usage creative",
          "square split-panel marketing creative" in auto, auto[:120])
    check("…product clean on the left, the same product in use on the right",
          "The left panel" in auto and "The right panel" in auto
          and "same physical product appears in both panels" in auto)
    check("…the usage half is a real photograph, not a studio shot",
          "not a studio shot and not a cut-out" in auto)
    check("…and the copy stays off it entirely",
          "RIGHT panel carries NO text of any kind" in auto)
    check("both compositing rules are sent, one per panel",
          "cut out onto the clean background" in auto
          and "sit physically IN the scene" in auto)
    check("the catalogue's use_cases become the setting the agent never wrote",
          "Bank CSP receipt printing" in auto and "Counter billing operations" in auto)
    check("…and its industries decide who is in the frame",
          "Banking and financial services" in auto)
    check("people are wanted in a scene, unlike every other layout",
          "hands interacting with the product are wanted" in auto)
    check("the product is still held to the reference photographs",
          "Do not redesign, restyle, simplify, embellish or invent" in auto)
    check("…and its branding may not be approximated into lookalike letters",
          "Never approximate a brand name" in auto)
    check("a screen may show an icon but never words or numerals",
          "NO words and NO numerals anywhere on it" in auto)

    # The gibberish receipt is a rendering failure the prompt can actually
    # prevent, and a printer is the worst case: printed output is the point.
    check("printed output and screens must be blank or blurred, never invented",
          "must be shown BLANK" in auto and "unreadable is correct, fake is not" in auto)
    check("the use_case words are context, not text to render",
          "Do not render any of those words as text" in auto)

    check("real specifications reach the creative",
          '"Print Speed: 70mm/s(Max)"' in auto, auto)
    check("…while catalogue junk rows do not",
          "USB Sand" not in auto and "N1.2LBUQ" not in auto)
    check("…and the model/brand rows are not repeated as specifications",
          '"Model: Dash58 Thermal Receipt Printer"' not in auto)
    check("still no price anywhere on a scene",
          "never render a price" in auto.lower())

    # A written scene must win over the catalogue fallback.
    written = build_prompt({
        "products": [printer], "layout": "scene",
        "scene": "a village CSP counter, the operator handing over a withdrawal receipt",
        "audience": "a Bank Mitra operator and an elderly customer",
    })
    check("an agent-written scene is used verbatim",
          "handing over a withdrawal receipt" in written)
    check("…and its audience too",
          "a Bank Mitra operator and an elderly customer" in written)
    check("…replacing the 'choose it yourself' fallback",
          "The setting is not specified" not in written)

    # A long catalogue value is shortened at a separator rather than dropped —
    # "Resolution: 500 DPI" is the best spec the scanner has.
    long_spec = build_prompt({"products": [{
        "name": "Scanner",
        "specifications": [{"key": "Resolution", "value": "500 DPI / 256 Gray Level"}],
    }]})
    check("a multi-part spec value is cut at the separator, not thrown away",
          '"Resolution: 500 DPI"' in long_spec, long_spec)

    print("\n── Two products on a scene: one photograph, both in focus ──")

    # A pair is usually sold as a pair because it is USED as a pair, so it gets
    # its own builder rather than being demoted to the poster's stacked panels.
    # These two share "Bank CSP counter", which is what decides the setting.
    scanner = {
        "name": "Dash FP-30 Fingerprint Scanner", "brand": "Dash", "model": "FP-30",
        "use_cases": ["Bank CSP counter", "Aadhaar eKYC"],
        "industries": ["Banking and financial services"],
        "key_benefits": ["Fast eKYC capture", "Rugged platen"],
        "features": ["Fast eKYC capture", "Rugged platen"],
        "specifications": [{"key": "Resolution", "value": "500 DPI"}],
    }
    counter_pair = {
        **printer,
        "use_cases": ["Bank CSP counter", "Counter billing operations"],
        "features": ["Ink-free printing", "70mm/s output"],
    }
    duo = build_prompt({
        "layout": "scene", "headline": "One counter, both jobs",
        "subheadline": "Print and verify",
        "cta": "Order Now",
        "products": [counter_pair, scanner],
        "reference_image_urls": ["https://x/1.png", "https://x/2.png",
                                 "https://x/3.png", "https://x/4.png"],
    })

    check("two products keep the scene layout instead of becoming a poster",
          "square split-panel marketing creative" in duo
          and "products together as a series" not in duo)
    check("both products are named",
          "Dash iSH58 Thermal Receipt Printer" in duo
          and "Dash FP-30 Fingerprint Scanner" in duo)
    check("the left panel carries both, neither hiding the other",
          "carrying BOTH products, one above the other" in duo
          and "may overlap, hide or crowd" in duo)
    check("the right panel is ONE moment holding both, not two pictures",
          "one place, one moment, one photograph" in duo)
    check("BOTH are kept sharp — the whole point of a two-product scene",
          "BOTH must be sharply in focus" in duo
          and "one plane of focus holds them both" in duo)
    check("…and neither may be hidden behind a hand or cropped away",
          "hidden behind a hand" in duo and "cropped" in duo)
    check("the model is told they are two products, never one hybrid",
          "never merge them into a single hybrid device" in duo
          and "never show either of them twice" in duo)
    check("each product gets its own job in the frame, not a side-by-side row",
          "own job in that moment rather than lining them up" in duo)
    check("the shared use case decides the setting",
          "both of these products are really used for Bank CSP counter" in duo)
    check("the reference photographs are mapped to the right product",
          "grouped by product in the order the products are named" in duo
          and "never carry a detail from one group into the other" in duo)
    check("each product's own labels reach its own block",
          '"Resolution: 500 DPI"' in duo and '"Print Speed: 70mm/s(Max)"' in duo)
    check("one shared headline and CTA, in the left panel only",
          '"One counter, both jobs"' in duo and '"Order Now"' in duo
          and "RIGHT panel carries NO text of any kind" in duo)
    check("the scene's photographic discipline still applies",
          "not a studio shot and not a cut-out" in duo
          and "must be shown BLANK" in duo)
    check("still no price on a two-product scene",
          "never render a price" in duo.lower())

    # A pair has to be labelled to be readable, and the live catalogue's names are
    # search titles: 77 and 89 characters, pipes and all. Set verbatim beside a
    # product photograph they are not a label, they are a paragraph.
    long_named = build_prompt({
        "layout": "scene",
        "products": [
            {"name": "Dash iSH58 Thermal Receipt Printer | Dual Bluetooth & USB "
                     "Connectivity | 58mm"},
            {"name": "Mantra L1 MFS110 Biometric Fingerprint Scanner with RD "
                     "Service for Aadhaar, Banking & eKYC"},
        ],
    })
    check("a search-title product name is trimmed before it is rendered",
          '"Dash iSH58 Thermal Receipt Printer"' in long_named
          and '"Mantra L1 MFS110 Biometric Fingerprint"' in long_named)
    check("…to a true prefix, so the creative cannot name a product that is not sold",
          all(images._display_name({"name": full}) and
              full.startswith(images._display_name({"name": full}))
              for full in ("Dash iSH58 Thermal Receipt Printer | Dual Bluetooth "
                           "& USB Connectivity | 58mm",
                           "Mantra L1 MFS110 Biometric Fingerprint Scanner with "
                           "RD Service for Aadhaar, Banking & eKYC",
                           "Morpho L1 MSO 1300 E3 IDEMIA Biometric Fingerprint "
                           "Scanner with RD Service for Aadhar Auth")))
    check("…a name that already fits is left exactly as it is",
          images._display_name({"name": "V380 Pro"}) == "V380 Pro")
    check("…and the model is told not to reach for the full title instead",
          "never its longer catalogue title" in long_named)
    check("the full name still identifies the product to the image model",
          "RD Service for Aadhaar, Banking & eKYC" in long_named)

    # _CSP_SCENE is written in the singular. A pair needs telling that the fixed
    # setting covers both of them, not whichever one it was reading about.
    csp_hardware = {
        "name": "Raivens USB GPS Receiver GPS 8.0",
        "categories": ["CSP Bank Hardware"],
        "use_cases": ["Vehicle Tracking"], "industries": ["Transportation"],
    }
    csp_pair = build_prompt({
        "layout": "scene",
        "products": [csp_hardware, {**csp_hardware, "name": "Raivens GPS 9.0"}],
    })
    check("a CSP pair is photographed at one counter, together",
          "CSP / Bank Mitra shop" in csp_pair
          and "photograph the pair there together, in one frame" in csp_pair)

    # No overlap in use_cases: the pair is anchored on the first product rather
    # than given an invented shared use.
    apart = build_prompt({
        "layout": "scene",
        "products": [
            {"name": "A", "use_cases": ["Rooftop mounts"]},
            {"name": "B", "use_cases": ["Kitchen counters"]},
        ],
    })
    check("with no shared use case, the frame is anchored on the first product",
          "built around the first product" in apart
          or "around the first product's most visually specific situation" in apart)
    check("…and the second is placed where it would really be, not invented",
          "Do not invent a use that those lists do not support" in apart)

    # Three is still a poster: three products being used at once is a picture of
    # none of them.
    trio = build_prompt({
        "layout": "scene", "headline": "Series",
        "products": [{"name": "A"}, {"name": "B"}, {"name": "C"}],
    })
    check("three products still fall back to the poster's panels",
          "products together as a series" in trio
          and "square split-panel marketing creative" not in trio)

    print("\n── CSP Bank Hardware is always shot at a CSP counter ──")

    # Everything in this category is sold to Bank Customer Service Point
    # operators and to nobody else, so the setting is a property of the category
    # rather than of the individual product record.
    #
    # This is not a nicety. The Raivens GPS 8.0 is in CSP Bank Hardware and its
    # use_cases read "Vehicle Tracking, Fleet Management, GIS Mapping" — so it was
    # rendered as a device on a truck driver's dashboard, while its own
    # description says "banking-grade geotagging, deployed in BOB, SBI, BOI, CBI
    # & UPGB Bank". The category knew what the use_cases had drifted away from.
    gps = {
        "name": "Raivens USB GPS Receiver GPS 8.0",
        "categories": ["CSP Bank Hardware"],
        "use_cases": ["Vehicle Tracking", "Fleet Management", "GIS Mapping"],
        "industries": ["Transportation", "Logistics"],
        "key_benefits": ["Fast satellite acquisition"],
    }
    csp = build_prompt({"products": [gps], "headline": "H"})

    check("a CSP-category product is placed at a CSP counter",
          "CSP / Bank Mitra shop" in csp, csp[:200])
    check("…and the misleading use_cases no longer choose the setting",
          "The right panel's setting is not specified" not in csp
          and "Vehicle Tracking" not in csp)
    check("…the cast is the operator and the customer, not 'Transportation'",
          "the CSP operator and the customer being served" in csp
          and "sells into Transportation" not in csp)
    check("…and the wrong settings are ruled out by name",
          "Do NOT place this product in a corporate office" in csp
          and "a vehicle" in csp)

    # An agent that writes a scene still gets to choose the moment, but not the
    # place — writing "a truck cab" for CSP hardware is the error being corrected.
    forced = build_prompt({
        "products": [gps], "headline": "H",
        "scene": "a driver checking a route from the cab of a lorry",
    })
    check("an agent-written scene is kept as the moment…",
          "checking a route" in forced)
    check("…but the CSP counter still wins where they conflict",
          "the CSP shop wins" in forced and "CSP / Bank Mitra shop" in forced)

    # Only this category. A power bank must not end up behind a bank counter.
    ordinary = build_prompt({"products": [{
        "name": "Power bank", "categories": ["Mobile Accessories"],
        "use_cases": ["daily commuting"],
    }]})
    check("a product outside the category is untouched by the rule",
          "CSP / Bank Mitra shop" not in ordinary
          and "daily commuting" in ordinary)
    check("…and a product with no category at all still works",
          "CSP" not in build_prompt({"products": [{"name": "X",
                                                   "use_cases": ["office use"]}]}))

    print("\n── One image is a flat charge, and the ledger must say so ──")

    # Four real generations on 2026-08-05 reported $0.1403, $0.1452, $0.1413 and
    # $0.1496 — a flat per-image charge, not a per-token one.
    check("the shipped estimate matches what an image actually costs",
          0.13 <= mcfg.IMAGE_COST_USD <= 0.16, str(mcfg.IMAGE_COST_USD))
    check("…which is about ₹12-13 a creative",
          12.0 <= mcfg.usd_to_inr(mcfg.IMAGE_COST_USD) <= 14.0,
          str(mcfg.usd_to_inr(mcfg.IMAGE_COST_USD)))

    # The fallback ran only when OpenRouter reported no cost — and priced the
    # image at the text token rate, $0.003 against a real $0.144. The wallet
    # ceiling is what stops a runaway agent; one fed 2% of true spend stops
    # nothing.
    fat = images._estimate_cost({"prompt_tokens": 1806, "completion_tokens": 1640})
    check("the fallback no longer prices an image as if it were text",
          fat == mcfg.IMAGE_COST_USD, str(fat))
    check("…and a call reporting no usage at all still costs the full amount",
          images._estimate_cost({}) == mcfg.IMAGE_COST_USD)
    check("…so the estimate never lands under the real charge",
          images._estimate_cost({"prompt_tokens": 99999}) >= 0.13)

    print("\n── The prompt is the admin's to correct before it is spent ──")

    # Approving a creative is the moment the money goes, and the faults that
    # survive the rules — an invented serial on a label, a setting that does not
    # suit the product — are legible in the instruction and invisible in a
    # summary. So the approval card shows the prompt and lets it be rewritten.
    mine = "Photograph the receiver on a workshop bench, label turned away from camera."
    check("an admin-written prompt is used verbatim, not merged",
          build_prompt({"products": [printer], "image_prompt_override": mine}) == mine)
    check("…and it wins over everything the builder would have said",
          "split-panel" not in build_prompt(
              {"products": [printer], "image_prompt_override": mine}))
    check("clearing the override falls back to the built prompt, not to nothing",
          build_prompt({"products": [printer], "image_prompt_override": "   "})
          == build_prompt({"products": [printer]}))

    # The layout instructions are for the model, not for the canvas. A Raivens
    # creative came back with "LEFT PANEL (40%)" and "RIGHT PANEL (60%)" typeset
    # across the bottom of the artwork.
    check("the model is told the layout words are never to be rendered",
          "may appear as text in the image" in auto)

    # A stock-photo look was the complaint about the first split creative.
    check("the usage half is shot as candid documentary, not as an advertisement",
          "CANDID DOCUMENTARY" in auto
          and "must not look like stock photography" in auto)
    check("…and the product panel is designed rather than a flat colour field",
          "not a product dropped on a flat colour field" in auto
          and "radial glow" in auto)

    # One unfetchable reference URL 400s the whole generation, so a single oddly
    # named catalogue photo used to take the entire creative down with it. Live
    # catalogue: 6 .avif and 1 uppercase .JPEG, across products 15, 88, 109, 136.
    check("an uppercase .JPEG is refused — the check upstream is case-sensitive",
          not images._fetchable("https://x/y/RAIVENS.JPEG"))
    check("…as is .avif, which the image API genuinely cannot read",
          not images._fetchable("https://x/y/a.avif"))
    check("ordinary extensions are still fetched",
          all(images._fetchable(f"https://x/y/a{e}")
              for e in (".png", ".jpg", ".jpeg", ".webp", ".gif")))
    check("a query string does not hide the extension",
          images._fetchable("https://x/y/a.png?v=2")
          and not images._fetchable("https://x/y/a.avif?v=2"))

    print("\n── 'photo' layout is still available for ad sets ──")

    photo = build_prompt({**spec, "layout": "photo"})
    check("photo layout still forbids all text",
          "No text, no words, no letters" in photo)
    check("photo layout does not render the headline",
          '"Extend Your Antenna"' not in photo)
    check("an unknown layout falls back to a real one, not to silence",
          build_prompt({**spec, "layout": "nonsense"})
          == build_prompt({**spec, "layout": "scene"}))

    print("\n── Copy hygiene ──")

    messy = build_prompt({
        "product": "X",
        "layout": "poster",
        "features": ["  • Stable Signal  ", "", "A" * 200, "d", "e", "f"],
    })
    check("blank feature entries are dropped",
          '""' not in messy)
    check("bullet characters and padding are stripped",
          '"Stable Signal"' in messy, messy)
    check("an over-long label is truncated to what fits one callout row",
          "A" * 25 not in messy and "A" * 24 in messy)
    check("no more than 6 callouts are ever requested",
          "exactly 5 of them" in messy, messy)
    check("the model is told not to merge or clip the labels",
          "never merge two labels" in messy and "never clip" in messy)
    check("a string of features is accepted, not just a list",
          '"One"' in build_prompt({"product": "X", "layout": "poster",
                                   "features": "One; Two"}))

    print("\n── A finished creative must be findable and postable ──")

    # The real production row (492161a8, 04 Aug 2026). The Social Media Manager
    # was asked to post it, called list_work eight times, and stopped without ever
    # reaching schedule_post — because every row it got back described nothing.
    from services.marketing.tools import _subject_of
    from services.marketing.tools.analytics import _summarise_work

    gated_creative = {
        "id": "492161a8", "kind": "creative", "agent": "content", "status": "done",
        "title": "Creative awaiting approval", "created_at": "2026-08-04 08:33:53",
        "payload": {
            "tool": "create_creative",
            "arguments": {"product": "Mantra Iris Scanner MIS100V2",
                          "angle": "Fast, secure Aadhaar authentication."},
            "image_url": "https://mtmdash.com/media/marketing/creatives/x.jpg",
        },
    }
    seen = _summarise_work([gated_creative])[0]
    check("an approved creative no longer summarises itself as nothing",
          seen["summary"] == "Fast, secure Aadhaar authentication.", str(seen["summary"]))
    check("the agent can tell WHICH product it is",
          seen["product"] == "Mantra Iris Scanner MIS100V2")
    check("the generated asset is exposed, so 'is there a picture?' is answerable",
          seen["asset_url"].endswith("x.jpg"))
    check("ready_to_post is true only when done AND an asset exists",
          seen["ready_to_post"] is True)

    not_done = {**gated_creative, "status": "queued"}
    check("a creative still generating is not advertised as postable",
          _summarise_work([not_done])[0]["ready_to_post"] is False)
    no_asset = {**gated_creative, "payload": {"arguments": {"product": "X"}}}
    check("…nor is a done row whose image failed to generate",
          _summarise_work([no_asset])[0]["ready_to_post"] is False)

    check("a gated row's title now names its subject, not just its kind",
          _subject_of({"product": "Mantra Iris Scanner MIS100V2"})
          == "Mantra Iris Scanner MIS100V2")
    check("…falling back through name/caption for non-creative tools",
          _subject_of({"caption": "Diwali offer is live"}) == "Diwali offer is live"
          and _subject_of({"objective": "leads"}) == "leads")
    check("no usable subject leaves the plain title rather than an empty suffix",
          _subject_of({"format": "image"}) == "")

    check("the hop budget has headroom for find-then-act tasks",
          mcfg.MAX_TOOL_HOPS >= 12, str(mcfg.MAX_TOOL_HOPS))

    print("\n── One clock: IST, everywhere ──")

    from datetime import datetime, timedelta, timezone
    from services.marketing.tools.workflow import _parse_when

    ist = timezone(timedelta(hours=5, minutes=30))
    drift = abs((store.now() - datetime.now(ist).replace(tzinfo=None)).total_seconds())
    check("store.now() is IST, not UTC", drift < 5, f"{drift:.0f}s off")

    # All three spellings of the same instant must land on the same stored value.
    # Stripping the offset (the old behaviour) shifted a +05:30 post by 5h30m.
    same = {
        _parse_when("2026-08-06T09:30:00+05:30"),
        _parse_when("2026-08-06T09:30:00"),
        _parse_when("2026-08-06T04:00:00Z"),
    }
    check("+05:30, bare and Z all resolve to one instant",
          len(same) == 1, str(same))
    check("…and that instant is 09:30 IST, the time a human meant",
          next(iter(same)).hour == 9 and next(iter(same)).minute == 30)
    check("a bare timestamp is read as IST, not UTC",
          _parse_when("2026-08-06T09:30:00").hour == 9)
    check("junk is refused rather than scheduled at a guessed time",
          _parse_when("not a time") is None and _parse_when("") is None)
    check("to_ist leaves a naive value alone",
          store.to_ist(datetime(2026, 8, 6, 9, 30)) == datetime(2026, 8, 6, 9, 30))

    print("\n── A finished creative must reach the Social agent by itself ──")

    # The chain used to stop dead at the creative. On 04 Aug 2026 the Top Manager
    # was asked to announce a product on Instagram and Facebook: it delegated,
    # the Content Creator made the creative, the creative was approved and
    # rendered — and no social row was ever created, so nothing was published.
    handed = {}
    real_create = store.create_work
    real_merge = store.merge_payload
    store.create_work = lambda **kw: (handed.update({"row": kw}), "s1")[1]
    store.merge_payload = lambda wid, patch: True
    executors.store = store

    executors._handoff_to_social("c-42", {
        "then_post_to": ["instagram", "facebook"],
        "product": "Epson PLQ-35 Passbook Printer",
        "product_ids": [77],
    }, media_kind="image")
    row = handed.get("row")
    check("a creative asking to be posted queues a social task", bool(row))
    check("…addressed to the Social Media Manager, not whoever made it",
          row["agent"] == "social", str(row.get("agent")))
    check("…carrying the creative id, so it need not search for it",
          row["payload"]["creative_id"] == "c-42")
    check("…and the platforms it must go to",
          row["payload"]["platforms"] == ["instagram", "facebook"])
    check("…and the products, so the caption can use their real benefits",
          row["payload"]["product_ids"] == [77])
    check("…as a QUEUED task, so it still passes the autonomy gate",
          row["status"] == "queued", str(row.get("status")))
    check("the instruction pins it to that creative, not a new one",
          "do not create a new creative" in row["payload"]["instruction"])

    # The handoff used to be opt-in, which made the whole chain depend on a model
    # remembering an optional argument. On 05 Aug 2026 the Top Manager delegated
    # "develop new creative assets for the upcoming ad campaigns" — no platform
    # named — so then_post_to came back empty, the creative rendered, went to
    # 'done', and NOTHING was ever queued for approval or posted. No row carried
    # an error, so the board looked healthy. Posting is now the default.
    handed.clear()
    executors._handoff_to_social("c-43", {"product": "X"}, media_kind="image")
    row = handed.get("row")
    check("a creative with no platforms named is still posted, not left to rot",
          bool(row))
    check("…to both feeds, because that is what an image post is",
          row and row["payload"]["platforms"] == ["instagram", "facebook"],
          str(row and row["payload"]["platforms"]))

    handed.clear()
    executors._handoff_to_social("c-44", {"then_post_to": ["nonsense"], "product": "X"},
                                 media_kind="image")
    row = handed.get("row")
    check("an unknown platform is not silently posted anywhere",
          row and "nonsense" not in row["payload"]["platforms"],
          str(row and row["payload"]["platforms"]))

    # A video is a Reel on both Meta surfaces plus a YouTube upload. This path did
    # not hand off AT ALL before — only the image branch called the handoff, so a
    # finished reel sat on the board exactly the way the image case did.
    handed.clear()
    executors._handoff_to_social("c-45", {"product": "X"}, media_kind="video")
    row = handed.get("row")
    check("a finished video goes to both Reels and YouTube",
          row and row["payload"]["platforms"] == ["instagram", "facebook", "youtube"],
          str(row and row["payload"]["platforms"]))

    # YouTube cannot publish a still, so asking for it on an image post is a
    # guaranteed failure that would sit in the queue being retried.
    handed.clear()
    executors._handoff_to_social("c-46", {"then_post_to": ["youtube"], "product": "X"},
                                 media_kind="image")
    row = handed.get("row")
    check("…but youtube is dropped from an image post rather than queued to fail",
          row and "youtube" not in row["payload"]["platforms"],
          str(row and row["payload"]["platforms"]))

    handed.clear()
    executors._handoff_to_social("c-47", {"asset_only": True, "product": "X"},
                                 media_kind="image")
    check("an asset the admin asked NOT to publish queues nothing", not handed)

    handed.clear()
    executors._handoff_to_social("c-48", {"handoff_task_id": "s0", "product": "X"},
                                 media_kind="image")
    check("a re-run of the same creative does not queue a second post", not handed)

    store.create_work = real_create
    store.merge_payload = real_merge

    print("\n── Captions carry what a caption edit and a language switch need ──")

    from services.marketing.tools import ToolContext, get as get_tool
    import services.marketing.tools.workflow as wf2
    post_rows: dict = {}
    wf2.store.create_work = lambda **kw: (
        post_rows.setdefault(f"p{len(post_rows)}", kw), f"p{len(post_rows) - 1}"
    )[1]
    wf2.store.get_work = lambda wid: {
        "id": wid, "kind": "creative", "status": "done",
        "payload": {"image_url": "https://x/y.jpg"},
    }

    post_tool = get_tool("schedule_post")
    post_tool.handler({
        "platforms": ["instagram", "facebook"],
        "caption": "📽️ अब हर दीवार बनेगी आपका पर्सनल थिएटर!",
        "language": "HI",
        "hashtags": ["#DaShProjector", "HomeTheater", "  "],
        "creative_id": "c1",
    }, ToolContext(agent="social"))
    saved = list(post_rows.values())[-1]["payload"]
    check("the caption's language is recorded, lowercased",
          saved["language"] == "hi", str(saved.get("language")))
    check("hashtags are stored without their leading '#'",
          saved["hashtags"] == ["DaShProjector", "HomeTheater"],
          str(saved.get("hashtags")))
    check("a caption with no language recorded still defaults to a value",
          "language" in saved)

    check("the tool asks for a long, structured caption, not a label",
          "THE CAPTION IS THE POST" in post_tool.description)
    check("…and spells out the hashtag and order-link parts",
          "hashtags" in post_tool.description and "Order now" in post_tool.description)
    check("…and forbids a price in the caption",
          "Never state a price" in post_tool.description)

    print("\n── One creative is one post, on every platform it belongs on ──")

    # On 05 Aug 2026 the Social Media Manager was told to post one creative "on
    # instagram and facebook". It called schedule_post TWICE — platforms
    # ["instagram"] and platforms ["facebook"] — producing two near-identical
    # approval rows. The admin approved one and rejected the other as a
    # duplicate, so the product went out on Facebook alone. The platform set is
    # no longer the model's to choose.
    from services.marketing.tools import dispatch

    wf2.store.get_work = lambda wid: {
        "id": wid, "kind": "creative", "status": "done",
        "payload": {"video_url" if wid == "vid" else "image_url": "https://x/y"},
    }

    one = post_tool.normalise({"platforms": ["facebook"], "creative_id": "c1"})
    check("a post asking for one feed is widened to both",
          one["platforms"] == ["instagram", "facebook"], str(one["platforms"]))

    vid = post_tool.normalise({"platforms": ["facebook"], "creative_id": "vid"})
    check("a video post carries both Reels and YouTube",
          vid["platforms"] == ["instagram", "facebook", "youtube"], str(vid["platforms"]))

    still = post_tool.normalise({"platforms": ["youtube"], "creative_id": "c1"})
    check("youtube is dropped from an image post — it cannot publish a still",
          "youtube" not in still["platforms"], str(still["platforms"]))

    extra = post_tool.normalise({"platforms": ["whatsapp"], "creative_id": "c1"})
    check("an extra platform the agent asked for is kept, not discarded",
          extra["platforms"] == ["instagram", "facebook", "whatsapp"],
          str(extra["platforms"]))

    none_asked = post_tool.normalise({"creative_id": "c1"})
    check("a post naming no platform at all still reaches both feeds",
          none_asked["platforms"] == ["instagram", "facebook"],
          str(none_asked["platforms"]))

    # The one that actually mattered. Social defaults to 'approve', and on that
    # path the handler NEVER RUNS — dispatch intercepts the call and the raw
    # arguments become the pending row. A rule enforced only inside the handler
    # was a rule that was off by default.
    _config.clear()
    stub.set_json("mkt_agents", {"social": {"autonomy": "approve", "enabled": True}})
    agents._invalidate()

    gated: dict = {}
    import services.marketing.tools as tools_pkg
    real_tools_create = tools_pkg.store.create_work
    tools_pkg.store.create_work = lambda **kw: (gated.update({"row": kw}), "g1")[1]

    reply = dispatch("schedule_post",
                     {"platforms": ["facebook"], "caption": "hi", "creative_id": "c1"},
                     ToolContext(agent="social"))
    held = gated.get("row")
    check("a gated post is still held for a human", "Queued for approval" in reply)
    check("…and the row the human sees names BOTH platforms, not the one asked for",
          held and held["payload"]["arguments"]["platforms"] == ["instagram", "facebook"],
          str(held and held["payload"]["arguments"].get("platforms")))

    # A post naming something that is not a creative must never reach the
    # approval queue. Verified live on 2026-08-05: asked to post product 107,
    # the Social Media Manager passed creative_id "107" — the PRODUCT id. The
    # handler's "no creative found" guard never ran, because on 'approve' the
    # handler never runs, so a post with no image at all was queued for a human
    # to approve. It would have failed on Instagram and gone out as bare text on
    # Facebook.
    gated.clear()
    tools_pkg.store.create_work = lambda **kw: (gated.update({"row": kw}), "g2")[1]
    wf2.store.get_work = lambda wid: (
        None if wid == "107" else {"id": wid, "kind": "creative", "status": "done",
                                   "payload": {"image_url": "https://x/y.jpg"}}
    )
    refused = dispatch("schedule_post",
                       {"platforms": ["instagram", "facebook"], "caption": "hi",
                        "creative_id": "107"},
                       ToolContext(agent="social"))
    check("a product id passed as creative_id is refused, not queued",
          "not a creative id" in refused, refused[:120])
    check("…and nothing was written for a human to approve", not gated)
    check("…the model is told how to find the real id",
          "list_work" in refused and "ready_to_post" in refused)

    # Instagram has no text-only post, so a post with no creative at all cannot
    # succeed there — say so before it is queued rather than at publish time.
    gated.clear()
    bare = dispatch("schedule_post",
                    {"platforms": ["instagram"], "caption": "hi"},
                    ToolContext(agent="social"))
    check("a post with no creative is refused for instagram",
          "no text-only post" in bare, bare[:120])
    check("…and still nothing was queued", not gated)

    # A creative that exists but has not rendered yet has nothing to post.
    gated.clear()
    wf2.store.get_work = lambda wid: {"id": wid, "kind": "creative",
                                      "status": "pending_approval", "payload": {}}
    ungenerated = dispatch("schedule_post",
                           {"platforms": ["facebook"], "caption": "hi",
                            "creative_id": "c9"},
                           ToolContext(agent="social"))
    check("a creative with no image yet is refused",
          "has no image yet" in ungenerated, ungenerated[:120])
    check("…so no picture-less post reaches the queue", not gated)

    tools_pkg.store.create_work = real_tools_create

    check("products carry the storefront link a caption needs",
          products.product_url("dash-projector").endswith("/shop/dash-projector"))
    check("a product with no slug falls back to the shop, not a 404",
          products.product_url("").endswith("/shop"))

    print("\n── The Ad Agent must say what it is advertising ──")

    campaign_rows: dict = {}

    def _cap_create(**kw):
        wid = f"c{len(campaign_rows)}"
        campaign_rows[wid] = kw
        return wid

    import services.marketing.tools.workflow as wf
    real_wf_create = wf.store.create_work
    wf.store.create_work = _cap_create
    products.by_ids = lambda ids: [by_id[i] for i in ids if i in by_id]

    tool = get_tool("propose_campaign")
    ctx = ToolContext(agent="ads")
    check("product_ids is a REQUIRED argument on propose_campaign",
          "product_ids" in tool.parameters["required"])

    tool.handler({"platform": "meta", "objective": "leads",
                  "daily_budget_inr": 500, "product_ids": [7]}, ctx)
    row = campaign_rows["c0"]["payload"]
    check("the campaign records which products it advertises",
          row["product_ids"] == [7], str(row["product_ids"]))
    check("…and names them, so an approver can read the proposal",
          row["products_label"] == "Mix 2000", row["products_label"])
    check("the summary carries the product, not just budget and objective",
          "Mix 2000" in row["summary"], row["summary"])

    refused = tool.handler({"platform": "meta", "objective": "leads",
                            "daily_budget_inr": 500, "product_ids": [4242]}, ctx)
    check("an id that is not in the catalogue is refused, not silently dropped",
          "None of those product_ids are in the visible catalogue" in str(refused),
          str(refused))
    check("…and no campaign row was written for it", len(campaign_rows) == 1)

    wf.store.create_work = real_wf_create

    print("\n── The daily review must be queued once, not once per worker ──")

    from datetime import datetime
    from services.marketing import manager

    # The scheduler runs inside every gunicorn worker. On 04 Aug 2026 two workers
    # both read an empty board at 09:00:00 and both inserted, so the store got two
    # identical daily reports. The database, not a prior read, has to arbitrate.
    created: dict = {}

    def _fake_create(**kw):
        wid = kw.get("work_id") or f"random-{len(created)}"
        if wid in created:
            return None          # primary-key collision, as MySQL would
        created[wid] = kw
        return wid

    real_create, real_enabled = store.create_work, agents.is_enabled
    store.create_work = _fake_create
    manager.store = store
    agents.is_enabled = lambda a: True
    manager.agent_registry = agents

    first = manager.queue_daily_review()
    second = manager.queue_daily_review()
    check("the first worker queues today's review", bool(first))
    check("the second worker gets None instead of a duplicate", second is None)
    check("exactly one row exists", len(created) == 1)
    check("the id is derived from the date, so it is stable across workers",
          first == f"daily-review-{datetime.now().strftime('%Y-%m-%d')}", str(first))

    manual = manager.queue_daily_review(force=True)
    check("an admin can still force a second review the same day", bool(manual))
    check("…and it does NOT reuse the deterministic id",
          manual != first and not str(manual).startswith("daily-review-"))
    check("the forced row is marked manual, not scheduler",
          created[manual]["payload"]["source"] == "manual")
    check("the scheduled row is still marked scheduler",
          created[first]["payload"]["source"] == "scheduler")

    agents.is_enabled = lambda a: False
    check("a switched-off Top Manager queues nothing at all",
          manager.queue_daily_review() is None)

    store.create_work, agents.is_enabled = real_create, real_enabled

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
