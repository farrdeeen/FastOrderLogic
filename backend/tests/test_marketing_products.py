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
from services.marketing import executors, products  # noqa: E402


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
         "image_url": "https://mtm-store.com/api/static/product_images/a.png"},
        {"product_id": 9, "name": "Finger Scanner", "model": "FS1", "brand": "mTm",
         "short_description": None, "price_inr": None,
         "image_url": ""},
    ]
    block = products.as_context_block(picked)

    check("the block tells the agent not to substitute or add products",
          "do not substitute" in block.lower() and "add" in block.lower())
    check("every picked product is named",
          "Mix 2000" in block and "Finger Scanner" in block)
    check("ids are carried so create_creative can pass one back",
          "[id 7]" in block and "[id 9]" in block)
    check("a real price is rendered as rupees",
          "₹24,500" in block, block)
    check("a missing price says so rather than printing ₹0",
          "price not set" in block and "₹0" not in block)
    check("the agent is told to pass product_id back",
          "product_id" in block)
    check("no selection produces no context at all (not an empty instruction)",
          products.as_context_block([]) == "")

    print("\n── Reference image: what makes the render match the real product ──")

    check("an explicit reference on the row wins",
          executors._reference_image({"reference_image_url": "https://x/y.png"})
          == "https://x/y.png")

    # by_ids / find_one are the only DB touchers; stub them to prove the ordering
    # of preference rather than the SQL.
    _by_name = {"Mix 2000": picked[0], "Finger Scanner": picked[1]}
    products.by_ids = lambda ids: [picked[0]] if list(ids) == [7] else []
    products.find_one = lambda ref: _by_name.get(ref)

    check("product_id resolves to the catalogue photo",
          executors._reference_image({"product_id": 7, "product": "anything"})
          == picked[0]["image_url"])
    check("an id beats the free-text name when both are present",
          executors._reference_image({"product_id": 7, "product": "Finger Scanner"})
          == picked[0]["image_url"])
    check("without an id, the product NAME is matched back to the catalogue",
          executors._reference_image({"product": "Mix 2000"})
          == picked[0]["image_url"])
    check("a matched product with no photo on file yields no reference",
          executors._reference_image({"product": "Finger Scanner"}) == "")
    check("an unmatched product yields no reference rather than a bad one",
          executors._reference_image({"product": "Nonexistent Thing"}) == "")

    print("\n── The creative must be a designed graphic, not a bare photo ──")

    from services.marketing.images import build_prompt

    spec = {
        "product": "DaSh Extension Cable", "product_brand": "DaSh",
        "product_model": "EXT-5M", "product_price_inr": 499.0,
        "product_description": "SMA male to female RF extension for GPS antennas.",
        "headline": "Extend Your Antenna",
        "subheadline": "5M and 10M lengths",
        "features": ["Stable Signal", "Durable Build"],
        "cta": "Order Now", "style_notes": "green and white",
        "reference_image_url": "https://mtm-store.com/product_images/a.png",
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
    check("the real catalogue price is rendered, formatted",
          '"₹499"' in poster, poster)
    check("the CTA is rendered", '"Order Now"' in poster)
    check("the admin's art direction reaches the image model",
          "green and white" in poster)
    check("the reference photo still anchors the product",
          "Do not redesign or restyle the product" in poster)
    check("it asks for a finished graphic, not a photograph",
          "not a bare photo" in poster)
    check("and forbids inventing copy — the claims must stay true",
          "do not invent any other text" in poster.lower())

    # Without explicit features the description is the source, never the model's
    # imagination.
    from_desc = build_prompt({k: v for k, v in spec.items() if k != "features"})
    check("with no feature list, the real description is the source material",
          "inventing nothing" in from_desc
          and "SMA male to female" in from_desc)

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
          "A" * 23 not in messy and "A" * 22 in messy)
    check("no more than 4 callouts are ever requested",
          "list of exactly 4 feature callouts" in messy, messy)
    check("the model is told not to merge or clip the labels",
          "do not merge" in messy and "never clip" in messy)
    check("a string of features is accepted, not just a list",
          '"One"' in build_prompt({"product": "X", "features": "One; Two"}))

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
