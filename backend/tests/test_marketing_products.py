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

    bare = build_prompt({"products": [
        {"name": "X", "short_description": "SMA male to female RF extension."}]})
    check("with neither, the real description is the source material",
          "invent nothing" in bare and "SMA male to female" in bare)
    check("…but the description is marked reference-only, never to be typeset",
          "do NOT render its sentences anywhere on the creative" in bare)

    print("\n── Two products become ONE creative, not two ──")

    two = build_prompt({
        "headline": "DaSh Camera Series",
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

    print("\n── 'photo' layout is still available for ad sets ──")

    photo = build_prompt({**spec, "layout": "photo"})
    check("photo layout still forbids all text",
          "No text, no words, no letters" in photo)
    check("photo layout does not render the headline",
          '"Extend Your Antenna"' not in photo)
    check("an unknown layout falls back to poster, not to silence",
          build_prompt({**spec, "layout": "nonsense"}) == poster)
    check("poster is the default when no layout is given",
          build_prompt(spec) == poster)

    print("\n── Copy hygiene ──")

    messy = build_prompt({
        "product": "X",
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
          '"One"' in build_prompt({"product": "X", "features": "One; Two"}))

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
    store.create_work = lambda **kw: (handed.update({"row": kw}), "s1")[1]
    executors.store = store

    executors._handoff_to_social("c-42", {
        "then_post_to": ["instagram", "facebook"],
        "product": "Epson PLQ-35 Passbook Printer",
        "product_ids": [77],
    })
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

    handed.clear()
    executors._handoff_to_social("c-43", {"then_post_to": [], "product": "X"})
    check("a creative that was NOT meant to be posted queues nothing", not handed)

    handed.clear()
    executors._handoff_to_social("c-44", {"then_post_to": ["nonsense"], "product": "X"})
    check("an unknown platform is not silently posted anywhere", not handed)

    store.create_work = real_create

    print("\n── Captions carry what a caption edit and a language switch need ──")

    from services.marketing.tools import ToolContext, get as get_tool
    import services.marketing.tools.workflow as wf2
    post_rows: dict = {}
    wf2.store.create_work = lambda **kw: (
        post_rows.setdefault(f"p{len(post_rows)}", kw), f"p{len(post_rows) - 1}"
    )[1]
    wf2.store.get_work = lambda wid: {
        "id": wid, "status": "done",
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
