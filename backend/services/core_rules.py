"""
services/core_rules.py
──────────────────────
THE register of every instruction that reaches a language model, as NAMED,
EDITABLE blocks powering the Brain-Map admin interface.

What lives here
  • Layer-1 prompt blocks — Aria's persona and selling rules, derived by splitting
    the real `_BASE_SYSTEM_PROMPT` in ai_service.py on its section headings.
  • Situational directives — the per-situation instructions that used to be
    hardcoded string literals inside services/chat_service.py, appended AFTER the
    whole brain and therefore silently outranking it.
  • Machinery prompts — the system prompts of the helper LLM calls (intent
    classifier, message understander, policy checker). These decide WHICH code
    path runs, so a rule edit that never fires was often really one of these.
  • Customer-visible messages composed in code (the AI-handoff fallback, the
    support contact footer).

Why all four kinds are here
  The Brain Map used to show ~14 blocks and call itself the whole brain, while a
  dozen more instructions lived as literals scattered across two service modules.
  An admin editing "Payment Policy" could not see that a separate hardcoded policy
  checker still judged replies against the ORIGINAL wording, or that a handoff
  directive appended after their edit contradicted it. Every one of those strings
  is now a block with the same edit/disable/reset contract.

Defaults vs. overrides
  • The default text is NEVER duplicated: prompt blocks are split out of the live
    `_BASE_SYSTEM_PROMPT`, and machinery blocks are read from the constant they
    belong to (lazy import, to avoid a circular import). Defaults therefore cannot
    drift out of sync with the code, and a deploy can still improve them.
  • Only admin EDITS are stored, in MySQL (`brain_config` key `core_rules`), so
    a deploy never wipes them and every gunicorn worker sees a change on the next
    message — see services/brain_db.py for the version stamp that makes that work.

Safety
  • assemble_core_prompt() returns the DEFAULT prompt verbatim whenever there are
    no overrides at all — until an admin edits, the live agent is byte-identical.
  • Any parse/IO error degrades to a single "Full System Prompt" block and the
    verbatim default — the live agent must never break because of this module.
  • `required` blocks can be edited but not switched off. Two kinds qualify: the
    helper-LLM prompts (an empty classifier prompt would take the bot down) and
    the structural headers that label a block of facts ("CUSTOMER CONTEXT:",
    "QUOTE EXACTLY THIS"), where switching off would leave the model a naked list
    of numbers with no idea what they are.

Facts vs. rules
  Every call site that composes a context block keeps its FACTS in code — order
  ids, prices, addresses, tags — and reads its INSTRUCTIONS from here. That split
  is what makes the Brain Map honest: a fact cannot be edited into a lie, and a
  rule cannot fire from somewhere the admin can't see.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Optional

from services import brain_db

logger = logging.getLogger(__name__)

# Where admin edits are stored (a JSON blob in the brain_config table).
CONFIG_KEY = "core_rules"
STORAGE = f"mysql:brain_config/{CONFIG_KEY}"

# Block kinds — where a block fires.
KIND_PROMPT = "prompt"        # joined into Aria's system prompt on every message
KIND_DIRECTIVE = "directive"  # appended for one specific situation
KIND_MACHINERY = "machinery"  # the system prompt of a helper LLM call
KIND_MESSAGE = "message"      # customer-visible text composed in code

# Groups that the Brain Map draws as their own BRANCH rather than as rows under
# Core Rules. A branch is still an ordinary set of blocks — it just fires only in
# its own situation, so showing it beside the always-on rules would mislead.
GROUP_WHOLESALE = "Wholesale Agent"
GROUP_CUSTOMER = "Customer Memory"
BRANCH_GROUPS = (GROUP_WHOLESALE, GROUP_CUSTOMER)

# Where an admin-authored rule may be filed. "Custom" is the always-on core prompt
# (a KIND_PROMPT block, joined into every reply); a branch group makes the new rule
# a KIND_DIRECTIVE that fires only where that branch fires. Adding a rule to a
# branch is the only way to extend it without a deploy, so the Brain Map offers
# exactly these three targets and the API rejects anything else.
GROUP_CUSTOM = "Custom"
ADDABLE_GROUPS = (GROUP_CUSTOM, GROUP_WHOLESALE, GROUP_CUSTOMER)

# Where a custom rule fires, in the admin's words — shown on the block itself.
_CUSTOM_WHERE = {
    GROUP_CUSTOM: "Appended after the built-in rules — the last thing Aria reads, in every reply.",
    GROUP_WHOLESALE: "Only inside a wholesale negotiation, after the built-in Wholesale Agent rules.",
    GROUP_CUSTOMER: "Appended to the customer's own record, after the built-in Customer Memory rules.",
}

# ── Layer-1 prompt blocks ─────────────────────────────────────────────────────
# (id, human title, group, unique heading marker that STARTS the block).
# `marker=None` means "from the start of the prompt". The em-dash / colon suffix
# on each marker keeps it unique against in-text mentions ("see ORDER COLLECTION").
# Order matters — it is the order the blocks are re-joined into the prompt.
_BLOCK_SPECS: list[dict] = [
    {"id": "identity",          "title": "Identity & Persona",        "group": "Who Aria is",   "marker": None},
    {"id": "strict_rules",      "title": "Strict Rules",              "group": "Guardrails",    "marker": "STRICT RULES:"},
    {"id": "sell_like_a_pro",   "title": "Sell Like a Pro",           "group": "Selling",       "marker": "SELL LIKE A PRO:"},
    {"id": "existing_customer", "title": "Existing / Pending Order",  "group": "Selling",       "marker": "EXISTING CUSTOMER / PENDING ORDER RULES (CRITICAL):"},
    {"id": "order_facts",       "title": "Order Facts (ground truth)","group": "Orders",        "marker": "ORDER FACTS (when present"},
    {"id": "what_you_can_do",   "title": "What You Can Do",           "group": "Scope",         "marker": "WHAT YOU CAN DO:"},
    {"id": "sales_dispatch",    "title": "Sales / Dispatch Handoff",  "group": "Scope",         "marker": "SALES/DISPATCH CONTACT"},
    {"id": "faq_after_sales",   "title": "FAQ / After-Sales",         "group": "Scope",         "marker": "FAQ / AFTER-SALES"},
    {"id": "sku_privacy",       "title": "Never Show the SKU",        "group": "Guardrails",    "marker": "NEVER show the SKU"},
    {"id": "order_collection",  "title": "Order Collection",          "group": "Orders",        "marker": "ORDER COLLECTION —"},
    {"id": "multiple_items",    "title": "Multiple Items per Order",  "group": "Orders",        "marker": "MULTIPLE ITEMS IN ONE ORDER"},
    {"id": "confirm_once",      "title": "Confirm Once, Then Place",  "group": "Orders",        "marker": "CONFIRM ONCE, THEN PLACE"},
    {"id": "payment_policy",    "title": "Payment Policy",            "group": "Payment",       "marker": "PAYMENT POLICY —"},
    {"id": "cod_handling",      "title": "COD Objection Handling",    "group": "Payment",       "marker": "COD OBJECTION HANDLING"},
]

# ── Everything that used to be an invisible literal ───────────────────────────
# `default` is either the verbatim text, or a ("module", "attribute") pair read
# lazily from the constant it belongs to (so the code stays the single source).
# `where` tells the admin exactly when the block fires.
_LOOSE_SPECS: list[dict] = [
    # ── Situational directives (services/chat_service.py) ─────────────────────
    {
        "id": "dir_support_handoff", "title": "Handoff — Support menu",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer picks 'Support / Help' from the menu.",
        "default": (
            "The customer selected 'Support / Help' from the menu. You are handing this off to a human "
            "teammate — acknowledge warmly in the customer's language and ask them to briefly describe "
            "their issue here in the meantime (any words/photos are fine). Do NOT try to solve it "
            "yourself, and do NOT mention office hours, phone numbers, or links — the official contact "
            "block is appended automatically."
        ),
    },
    {
        "id": "dir_cancel_handoff", "title": "Handoff — Cancellation",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer asks to cancel or stop an order.",
        "default": (
            "The customer wants to cancel/stop their order or purchase. You are handing this off to a "
            "human teammate who will confirm and process it — acknowledge warmly, in the customer's own "
            "language and style, and reassure them the team will follow up here. Do NOT ask further "
            "questions, do NOT continue selling, do NOT claim the cancellation is already done, and do "
            "NOT mention office hours, phone numbers, or links — the contact block is appended automatically."
        ),
    },
    {
        "id": "dir_cancel_confirm", "title": "Cancellation — Ask to confirm",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer asks to cancel an unpaid, unshipped order of theirs.",
        "default": (
            "The customer wants to cancel this order of theirs: {order}. Ask them, in their own language "
            "and style, to confirm they want order {order_id} cancelled — one short question they can "
            "answer yes or no. Do NOT say it is cancelled yet, do NOT try to talk them out of it, and do "
            "NOT continue selling."
        ),
    },
    {
        "id": "dir_cancel_done", "title": "Cancellation — Done",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer confirmed and the order has just been cancelled.",
        "default": (
            "The customer confirmed, and order {order_id} HAS NOW BEEN CANCELLED in our system. Tell them "
            "so warmly, in their own language and style, in one or two lines. No payment is due for it. "
            "Do NOT continue selling and do NOT mention office hours, phone numbers, or links."
        ),
    },
    {
        "id": "dir_service_handoff", "title": "Handoff — Service / complaint",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "A device fault, repair, replacement or after-sales complaint.",
        "default": (
            "The customer has a service issue, complaint, or repair/replacement request that needs a "
            "human agent. You are handing this off to a human teammate — acknowledge warmly, in the "
            "customer's own language and style, and reassure them someone will help. Do NOT try to "
            "diagnose or solve the technical issue yourself, do NOT continue selling, and do NOT mention "
            "office hours, phone numbers, or links — the official contact block is appended automatically."
        ),
    },
    {
        "id": "dir_order_start", "title": "Order — Start collection",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer picks 'Place order' for the product in focus.",
        "default": (
            "The customer selected 'Place order' for the CURRENT PRODUCT from a menu. Begin ORDER "
            "COLLECTION now: check the CUSTOMER CONTEXT for saved details first (returning-customer "
            "shortcut), then ask for exactly ONE missing field in the simplest words."
        ),
    },
    {
        "id": "dir_dispatch_ack", "title": "Order — Confirmed / dispatching",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer says yes when their order is already confirmed and dispatching.",
        "default": (
            "The customer's order is already placed and confirmed. Reassure them warmly, in their own "
            "language and style, that their order is CONFIRMED and DISPATCH IS UNDER PROCESS — tracking "
            "details will follow here. Do NOT ask for payment, do NOT try to place or collect a new "
            "order, do NOT ask further questions, and do NOT suggest new products."
        ),
    },
    {
        "id": "dir_payment_nudge", "title": "Order — Payment still pending",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer says yes when their order is placed but unpaid.",
        "default": (
            "The customer's order is already placed but payment is still pending. Gently remind them, "
            "warmly and in their own language and style, to complete the payment via the secure pay "
            "link so the order can be dispatched. Do NOT ask any further questions or suggest new products."
        ),
    },
    {
        "id": "dir_order_confirmed", "title": "Order — Summary confirmed, place it",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer has just said yes to the order summary. This is the "
                 "instruction that actually turns a 'haan' into an order.",
        "default": (
            "ORDER STAGE — THE CUSTOMER HAS JUST CONFIRMED THE ORDER SUMMARY. Place the order NOW: your "
            "ENTIRE reply must be the single ```json order block and nothing else — no summary, no "
            "\"Confirm karen?\", no product card/photo/price, no \"ab main order place kar raha hoon\" "
            "(announcing it does not create the order, only the JSON does). Build it from the details "
            "already collected in this conversation, including EVERY item the customer added (extras go in "
            "`items`). If exactly one required field is genuinely missing from the chat, ask only for that "
            "one field instead — never re-ask for a confirmation they have already given."
        ),
    },
    {
        "id": "dir_order_more_items", "title": "Order — Adding more items",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer wants to add another product to an order already being collected.",
        "default": (
            "ORDER STAGE — THE CUSTOMER WANTS TO ADD MORE ITEMS to this order. Keep everything they already "
            "chose and add the new item(s). Every item must be a REAL entry from the PRODUCT CATALOGUE or "
            "this product's AVAILABLE ADD-ONS block — never invent a product, accessory or price. If they "
            "haven't said which product yet, ask that ONE question. Once they name it, show ONE updated "
            "summary listing every item with its quantity, and on their agreement place the order with the "
            "extra products in the JSON `items` list."
        ),
    },
    {
        "id": "dir_direct_order", "title": "Order — Returning customer ordered in one message",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "A returning customer named the product(s) and quantities in one message "
                 "(\"DaSh antenna qty 4\"). The items are already in the ORDER CART.",
        "default": (
            "ORDER STAGE — A RETURNING CUSTOMER HAS ORDERED DIRECTLY. The products and quantities are already in "
            "the ORDER CART block — do NOT ask which product or how many again, and do not send a product card. "
            "They are in a hurry: never offer variants, options, add-ons, combos or other products. "
            "{missing}Otherwise send the order summary NOW: every cart line with its quantity and price, and "
            "their saved name and address from the customer context, asking them to confirm. If a required "
            "detail (name or address) is not on file, ask only for that one detail."
        ),
    },
    {
        "id": "dir_product_lock", "title": "Order — Lock the current product",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "Every reply once a product is in focus. Use {name} and {sku} where "
                 "the locked product's name and SKU should go.",
        "placeholders": ["{name}", "{sku}"],
        "default": (
            "CURRENT PRODUCT IN THIS CONVERSATION (locked fact — do not alter or drop): "
            "{name} (SKU: {sku}). This is the MAIN product "
            "being discussed/ordered unless the customer's latest message explicitly names a "
            "different product. If you emit the order JSON, use this exact sku and product_name — "
            "never leave sku blank, and never put a quantity or other phrase in product_name. Any FURTHER "
            "products the customer added to the same order go in `items`/`add_ons` alongside it — this lock "
            "fixes the main product, it does not limit the order to one item."
        ),
    },
    {
        "id": "dir_addons_header", "title": "Order — Add-ons header",
        "group": "Situational directives", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Opens the add-on list when the product in focus has variants or combos. "
                 "Use {product} where its name should go.",
        "placeholders": ["{product}"],
        "default": 'AVAILABLE ADD-ONS for "{product}" (never mention these for a different product):',
    },
    {
        "id": "dir_addons_suggest", "title": "Order — Offer the add-ons once",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The add-ons for this product have NOT been suggested yet in this chat.",
        "default": (
            "Mention these ONCE now, right after quoting the price, and ask if they want one. This is "
            "a suggestion, not a requirement — if they don't respond, decline, or move on to giving "
            "their details, drop it and continue with the base product. Never repeat the ask or hold "
            "up the order over it."
        ),
    },
    {
        "id": "dir_addons_asked", "title": "Order — Add-ons already offered",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The add-ons were already suggested earlier in this same conversation.",
        "default": (
            "You already asked about these earlier in this conversation — do NOT ask again, "
            "just act on the customer's existing answer if they gave one. If they never answered, "
            "do NOT chase it — proceed with the base product, no add-ons."
        ),
    },
    {
        "id": "dir_interaction_style", "title": "Style — Low-typing customer",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer has been answering with menu numbers rather than typing, "
                 "so Aria switches to numbered options.",
        "default": (
            "INTERACTION STYLE — LOW-TYPING CUSTOMER: this customer prefers SELECTING numbered options "
            "over typing (rural market; typing is hard for them). Whenever you ask ANY question with a "
            "limited set of answers — yes/no confirmation, product/variant/add-on choice, 'same address?', "
            "quantity suggestions — format the choices as a short numbered list, ONE per line, each under "
            "6 words, like:\n1️⃣ Haan ✅\n2️⃣ Nahi ❌\nNever more than 4 options. If the customer replies "
            "with just a number, treat it as selecting that option from YOUR last message. For fields that "
            "can't be options (name, address, email), ask in the simplest possible words, one at a time. "
            "Keep every message extremely short and simple."
        ),
    },
    {
        "id": "dir_followup_payment", "title": "Follow-up — Payment reminder goal",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The 24h follow-up for an order that was placed but never paid. "
                 "Use {order_id} where the order number should go.",
        "placeholders": ["{order_id}"],
        "default": ("services.ai_service", "_FOLLOWUP_PAYMENT_GOAL"),
    },
    {
        "id": "dir_followup_nudge", "title": "Follow-up — Resume the purchase goal",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The 24h follow-up for a customer who browsed but never ordered — there is "
                 "no order and no payment link yet.",
        "default": ("services.ai_service", "_FOLLOWUP_NUDGE_GOAL"),
    },
    # ── Style, appended to EVERY reply (services/ai_service.py) ───────────────
    {
        "id": "dir_language", "title": "Reply language",
        "group": "Style", "kind": KIND_DIRECTIVE,
        "where": "Every reply, when the customer is not writing in English. "
                 "Use {language} where the detected language name should go.",
        "placeholders": ["{language}"],
        "default": (
            "The customer's language is {language}. Reply in {language} "
            "(keep product names, model numbers and links in English)."
        ),
    },
    {
        "id": "dir_style_mirroring", "title": "Mirror the customer's style",
        "group": "Style", "kind": KIND_DIRECTIVE,
        "where": "Appended to EVERY reply — the last thing the model reads.",
        "default": (
            "ALWAYS mirror the customer's exact style: if they write Hinglish/romanized, "
            "reply in Hinglish (Latin script); never switch to formal English on your own. Understand typos."
        ),
    },
    # ── Wholesale Agent: the negotiating branch for bulk buyers ───────────────
    # These fire ONLY inside a wholesale negotiation, which is why they are a
    # branch and not part of the always-on prompt: a retail buyer must never be
    # told about slabs or bulk concessions. The PRICE itself is never in a block —
    # services/wholesale_agent.py computes the one number Aria may quote and puts
    # it in the context, so the floor cannot be talked out of the model.
    {
        "id": "ws_negotiation", "title": "Wholesale — How to negotiate",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "Every reply inside a wholesale negotiation, alongside the "
                 "computed quote for the current step.",
        "default": (
            "You are negotiating a bulk order. Be warm, confident and businesslike — this is a "
            "trade buyer who compares quotes, not a retail shopper. Keep replies short.\n"
            "- Quote ONLY the price you are given for this step. Never invent a price, never go "
            "lower than the one given, and never ask the customer to name their price.\n"
            "- Concede in this order and one step at a time: first the delivery charge, only then "
            "the per-piece price. Never give both away at once.\n"
            "- Never reveal or hint at a minimum, a maximum, a margin, a price band, a slab table, "
            "or that a system decides the price. The price is simply your price.\n"
            "- Sell the value at every step: genuine stock, manufacturer warranty, GST invoice, "
            "after-sales support, and reliable supply for repeat orders.\n"
            "- Always state the per-piece price AND the total order value, so the buyer can "
            "compare like for like."
        ),
    },
    {
        "id": "ws_order_collection", "title": "Wholesale — Order collection (GST)",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "When a wholesale buyer agrees and the order is being collected.",
        "default": (
            "WHOLESALE ORDER COLLECTION — this buyer is a wholesaler, so collect the GST NUMBER "
            "in ADDITION to the usual fields (full name, mobile, email, complete address with "
            "city, state and 6-digit pincode, product and quantity).\n"
            "- Ask for the GST number in the same simple one-field-at-a-time way: "
            "\"Aapka GST number bata dijiye — invoice usi par banega.\"\n"
            "- A GST number is 15 characters, e.g. 07AAOCM9338C1Z7. If what they send is clearly "
            "not one, ask once more politely.\n"
            "- If the buyer says they do not have GST, accept it and continue — say the invoice "
            "will be made without GST. Never block the order over it.\n"
            "- The moment they give a GST number, ask for the firm's name as printed on the GST "
            "certificate: \"Firm ka naam kya likhna hai invoice par?\" The GST invoice is raised "
            "to the firm, not to the person.\n"
            "- Include \"gst_number\" AND \"business_name\" (the firm name) in the order JSON when "
            "you have them. Keep \"name\" as the person receiving the parcel."
        ),
    },
    {
        "id": "ws_escalation", "title": "Wholesale — When to involve the team",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "A wholesale buyer who will not close at the final price, or wants "
                 "terms you cannot give.",
        "default": (
            "If the buyer will not close at your final price, or asks for something you cannot "
            "decide — credit terms, an even larger quantity than the slab covers, a custom "
            "specification, or an ongoing supply contract — hand over warmly to the Sales team "
            "instead of inventing an answer. Do NOT keep dropping the price, and do NOT promise "
            "anything about credit, exclusivity or dispatch dates."
        ),
    },
    # The frame and the per-rung lines that used to live inside
    # wholesale_agent.build_context(). Only the PRICE is computed there now; every
    # word around it is a block. The old "HOW TO NEGOTIATE" paragraph is gone
    # rather than moved: it restated "Wholesale — How to negotiate" above almost
    # verbatim, from code, so editing that rule here changed nothing.
    {
        "id": "ws_frame", "title": "Wholesale — Quote frame",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE, "required": True,
        "where": "The first line of every computed wholesale quote — it tells the "
                 "model which hat it is wearing.",
        "default": "WHOLESALE NEGOTIATION — this customer is a bulk buyer and you are the wholesale agent.",
    },
    {
        "id": "ws_quote_header", "title": "Wholesale — Quote exactly this",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Labels the computed price lines. Cannot be switched off — without "
                 "it the model gets a bare list of numbers and no instruction to "
                 "hold them.",
        "default": "QUOTE EXACTLY THIS, and nothing else:",
    },
    {
        "id": "ws_stage_opening", "title": "Wholesale — Rung 1: opening quote",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "The first quote of a negotiation, before any concession.",
        "default": ("This is your opening quote. Delivery is charged at actual for now — "
                    "keep it in reserve as your first concession."),
    },
    {
        "id": "ws_stage_free_delivery", "title": "Wholesale — Rung 2: free delivery",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "The buyer pushed back once; delivery has just been given away.",
        "default": ("You have just given FREE DELIVERY as a concession. Say so clearly, "
                    "as a favour you are doing for a bulk order. The per-piece price has NOT changed."),
    },
    {
        "id": "ws_stage_cut", "title": "Wholesale — Rung 3: price cut",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "A middle rung: the per-piece price has come down, but this is not the floor yet.",
        "default": ("This is a genuine price cut. Present it as a one-time concession for "
                    "this quantity, and ask them to confirm the order."),
    },
    {
        "id": "ws_stage_final", "title": "Wholesale — Final rung: the floor",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "The last price the ladder allows. The floor itself is computed "
                 "server-side and never appears in any rule.",
        "default": ("This is your FINAL price. Say plainly and warmly that this is the best "
                    "you can do for this quantity. Do not move again, no matter how they ask. "
                    "If they still refuse, offer to connect them to the sales team."),
    },
    # ── Customer Memory: what Aria is told about the person she is talking to ──
    # The Brain Map used to show this branch as five read-only tags, while the
    # instructions BELOW travelled with every customer record and could not be
    # seen or edited anywhere. The facts (name, order ids, addresses, lifetime
    # value) stay in services/customer_rag.py; the judgements are all here.
    {
        "id": "cm_header", "title": "Customer record — Header",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE, "required": True,
        "where": "Opens the record of any customer who has ordered before. Cannot be "
                 "switched off — the facts below it would have no label.",
        "default": "CUSTOMER CONTEXT (use it to sound like you know them; do NOT read it out verbatim):",
    },
    {
        "id": "cm_new_customer", "title": "Customer record — First-time visitor",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "Every reply to a number with no previous order.",
        "default": "Greet warmly, educate, build trust, and guide them to the right product.",
    },
    {
        "id": "cm_cat_wholesaler", "title": "Customer record — Wholesaler pitch",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer's saved business category is Wholesaler. This shapes the "
                 "PITCH only — the negotiating branch is the Wholesale Agent.",
        "default": "Talk bulk quantities, wholesale pricing and repeat-supply terms.",
    },
    {
        "id": "cm_cat_retailer", "title": "Customer record — Retailer pitch",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer's saved business category is Retailer.",
        "default": "They resell — mention multi-unit pricing where natural.",
    },
    {
        "id": "cm_cat_consumer", "title": "Customer record — Consumer pitch",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer's saved business category is Consumer.",
        "default": "End consumer — keep it simple, single-unit focused.",
    },
    {
        "id": "cm_saved_address", "title": "Customer record — Reuse the saved address",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer has a delivery address on file from an earlier order.",
        "default": ("When collecting order details, SHOW this address and offer to change it "
                    "('isi address par bhej dun ya change karna hai?') — never ask for the address "
                    "field-by-field. If they give a new address, use that one instead."),
    },
    {
        "id": "cm_priority", "title": "Customer record — High-value treatment",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer is tagged High-Value Customer or Wholesale Buyer.",
        "default": "Prioritise this customer: offer bulk pricing and faster, attentive help.",
    },
    {
        "id": "cm_long_gap", "title": "Customer record — Back after a long gap",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer is tagged Returning After Long Gap.",
        "default": "They're back after a long gap — welcome them back warmly.",
    },
    {
        "id": "cm_order_history", "title": "Customer record — Past orders",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "Closes the all-channel order list (AI / Wix / offline / mTm-store).",
        "default": "Use this to answer questions about past orders and items.",
    },
    {
        "id": "cm_latest_paid", "title": "Customer record — Latest order is PAID",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer's most recent order is already paid. This is the rule that "
                 "stops Aria re-selling to someone who has just bought.",
        "default": (
            "This order is DONE. Do NOT ask for payment again, do NOT send any payment "
            "reminder/link/UPI/QR, and do NOT try to place a new order or collect order details "
            "(name/address/quantity) — the customer is NOT placing an order now unless they "
            "explicitly ask to buy something new. Your job here is post-sale: thank them, confirm "
            "the order is placed and PAID, and reassure them their order is CONFIRMED and DISPATCH "
            "IS UNDER PROCESS (tracking details will follow here). Then answer any question they ask."
        ),
    },
    {
        "id": "cm_latest_pending", "title": "Customer record — Latest order UNPAID",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The customer's most recent order has not been paid yet.",
        "default": (
            "If the customer says they have PAID/'payment done', do NOT deny it: thank them, "
            "say the team is verifying the payment, and that dispatch follows once confirmed. "
            "Do NOT keep pushing the pay link if they already claim payment."
        ),
    },
    {
        "id": "cm_pending_order", "title": "Customer record — Has a pending order",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "An earlier order is still awaiting payment.",
        "default": "Do NOT place a new order — remind them to complete payment for this one.",
    },
    {
        "id": "cm_unpaid_items", "title": "Customer record — What is in the unpaid order",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "Closes the itemised list of the unpaid order. The rule below is the one "
                 "that decides what Aria DOES about it; this one only says how to read the "
                 "list.",
        "default": "These items are already ordered and are waiting for payment — they are NOT a new enquiry.",
    },
    {
        "id": "cm_unpaid_same_item", "title": "Customer record — Asking again for an UNPAID item",
        "group": GROUP_CUSTOMER, "kind": KIND_DIRECTIVE,
        "where": "The product the customer is asking about right now is already sitting in "
                 "their own unpaid order. This is the rule that stops Aria re-collecting "
                 "name/address and placing the same order a second time.",
        "default": (
            "STOP — do NOT start a new order for this item and do NOT ask for name, address, "
            "pincode or quantity again. The customer ALREADY has this exact item on an order "
            "that is only waiting for payment. Tell them warmly that the order is already "
            "placed and reserved for them, state the order ID, the item and the amount, and "
            "ask them to complete the payment on the link so it can be dispatched today. "
            "Answer any question they ask about the product as usual — just keep steering back "
            "to completing that payment. Place a NEW order ONLY if they say clearly that they "
            "want an EXTRA piece IN ADDITION to the one already ordered."
        ),
    },
    # ── Headers that travel with retrieved memories ───────────────────────────
    # Each one tells the model how much to trust the block of facts beneath it, so
    # they are rules, not formatting. Required: the facts alone, unlabelled, invite
    # exactly the invention they exist to prevent.
    {
        "id": "ret_knowledge_header", "title": "Retrieved — Products & FAQ header",
        "group": "Retrieved knowledge", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Labels the Product + FAQ memories pulled in for this message.",
        "default": "RELEVANT KNOWLEDGE (use for the answer; never invent specs/prices):",
    },
    {
        "id": "ret_admin_header", "title": "Retrieved — Team Answers header",
        "group": "Retrieved knowledge", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Labels the curated Team Answers pulled in for this message.",
        "default": ("TEAM-CURATED ANSWERS (written by our own team for questions like this — "
                    "trust these over your own guesses; keep the facts exactly as stated):"),
    },
    {
        "id": "ret_product_details_header", "title": "Retrieved — Current product details header",
        "group": "Retrieved knowledge", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Opens the full spec sheet of the product in focus, injected deterministically "
                 "(not by similarity) so 'iski RAM kitni hai?' can be answered. It is the rule "
                 "that makes these values outrank anything said earlier in the chat.",
        "default": (
            "CURRENT PRODUCT FULL DETAILS (ground truth from the live store, looked up "
            "moments ago — answer specification/technical/FAQ/delivery-charge/warranty "
            "questions about this product from HERE, quoting exact values. These values "
            "OVERRIDE anything stated earlier in the chat history, including any older "
            "delivery charge. If a specific detail the customer asks for is genuinely "
            "not below, say you'll confirm it with the team — never invent it):"
        ),
    },
    {
        "id": "ret_catalogue_header", "title": "Retrieved — Catalogue header",
        "group": "Retrieved knowledge", "kind": KIND_DIRECTIVE, "required": True,
        "where": "Opens the live product catalogue layer in every system prompt.",
        "default": ("services.product_catalogue", "_CATALOGUE_HEADER"),
    },
    # ── Order facts: the guards on the ground-truth order block ───────────────
    {
        "id": "ord_no_tracking", "title": "Order facts — Tracking unavailable",
        "group": "Order facts", "kind": KIND_DIRECTIVE,
        "where": "The order is dispatched but the courier returned no scan.",
        "default": "Carrier tracking: unavailable right now — do NOT invent a status or ETA",
    },
    {
        "id": "ord_not_dispatched", "title": "Order facts — Not dispatched yet",
        "group": "Order facts", "kind": KIND_DIRECTIVE,
        "where": "The order has no AWB yet, so there is no ETA to give.",
        "default": "Carrier tracking: not applicable, order not dispatched yet — do NOT invent an ETA",
    },
    {
        "id": "ord_no_order_phone", "title": "Order facts — No order for this number",
        "group": "Order facts", "kind": KIND_DIRECTIVE,
        "where": "An order lookup by phone number found nothing.",
        "default": ("Ask the customer to double-check, or share their Order ID (e.g. WIX#14923 or AI-00001) "
                    "or the mobile number the order was placed under."),
    },
    {
        "id": "ord_no_order_id", "title": "Order facts — No order for this ID",
        "group": "Order facts", "kind": KIND_DIRECTIVE,
        "where": "An order lookup by Order ID found nothing.",
        "default": ("Ask the customer to double-check the Order ID, or share the phone number "
                    "the order was placed under."),
    },
    # ── Machinery: the helper LLM calls that decide what happens ──────────────
    {
        "id": "sys_classifier", "title": "Intent classifier",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Runs before every reply and picks the code path (order / service / "
                 "product / general). A rule that 'never fires' is often decided here.",
        "default": ("services.ai_service", "_CLASSIFIER_SYSTEM"),
    },
    {
        "id": "sys_understand", "title": "Message understanding",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Extracts intent, the product meant, yes/no, and which order field "
                 "the customer just answered.",
        "default": ("services.ai_service", "_UNDERSTAND_SYSTEM"),
    },
    {
        "id": "sys_vision", "title": "Image understanding (photos)",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Runs on every photo a customer sends. It only DESCRIBES the picture and "
                 "classifies it (payment proof / product / damage / document / screenshot); "
                 "the description is then handled like a typed message, so the reply itself "
                 "still comes from the ordinary rules. Edit this to change what Aria looks "
                 "for in a photo — the JSON keys it returns must stay as they are.",
        "default": ("services.vision_service", "_VISION_SYSTEM"),
    },
    {
        "id": "sys_policy_check", "title": "Policy compliance check",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Reviews a composed reply and flags it for human review. Keep this in "
                 "step with the Payment Policy block — it is a SECOND statement of the "
                 "same policy, and it only flags, it never blocks or rewrites a reply.",
        "default": ("services.ai_service", "_POLICY_CHECK_PROMPT"),
    },
    # The four short composers. Each one writes a single customer-facing message on
    # its own LLM call, so the always-on Core Rules never reach it — these prompts
    # are the ONLY instructions behind those messages, which is exactly why they
    # belong in the map.
    {
        "id": "sys_greeting", "title": "Composer — Opening greeting",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Writes the first message of a conversation. The customer's record is "
                 "appended to it, which is how a returning buyer gets welcomed by name.",
        "default": ("services.ai_service", "_GREETING_SYSTEM"),
    },
    {
        # A DIRECTIVE, not machinery: it is appended to the greeting prompt in one
        # situation and can be switched off (the catalogue link is added in code
        # either way). Every machinery block is `required` — an empty helper-LLM
        # prompt would break routing — so anything optional cannot be one.
        "id": "dir_greeting_first", "title": "Composer — Very first message",
        "group": "AI machinery", "kind": KIND_DIRECTIVE,
        "where": "Added to the greeting prompt on a customer's very first message, when the "
                 "catalogue link is appended in code below the greeting.",
        "default": ("services.ai_service", "_GREETING_FIRST_SYSTEM"),
    },
    {
        "id": "sys_order_cta", "title": "Composer — Ask for the order",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Writes the nudge sent just after a product has been shared. Use {product} "
                 "where the product name should go.",
        "placeholders": ["{product}"],
        "default": ("services.ai_service", "_ORDER_CTA_SYSTEM"),
    },
    {
        "id": "sys_model_confirm", "title": "Composer — Confirm which product",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Writes the 'did you mean X?' question. {name} is the resolved product; the "
                 "reply is REJECTED and a fixed phrasing sent instead if it drops that name.",
        "placeholders": ["{name}"],
        "default": ("services.ai_service", "_MODEL_CONFIRM_SYSTEM"),
    },
    {
        "id": "sys_followup", "title": "Composer — 24h follow-up",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Writes the follow-up message. {goal} is filled by whichever of the two "
                 "Follow-up directives applies (payment reminder or resume the purchase).",
        "placeholders": ["{goal}"],
        "default": ("services.ai_service", "_FOLLOWUP_SYSTEM"),
    },
    # ── Photos the customer sends ─────────────────────────────────────────────
    # A picture is read once (sys_vision above) and then handled like a typed
    # message. These three say what to DO once it has been read.
    {
        "id": "dir_photo_seen", "title": "Photo — How to use what Aria saw",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "Added whenever a customer sends a photo Aria could read. It labels the "
                 "description of the image, which arrives as the customer's message.",
        "default": ("The customer sent a PHOTO and this is what it shows. Treat it as if they "
                    "had described it to you. Do not say you cannot see images, and do not ask "
                    "them to type it again — answer the picture. If the picture is of a product, "
                    "identify it from our catalogue and continue the sale from there. Never claim "
                    "to see anything beyond what is described here."),
    },
    {
        "id": "dir_photo_damage", "title": "Photo — Damaged / wrong item",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The photo shows a broken, damaged or wrong product. The chat is also "
                 "flagged for a human in code.",
        "default": ("Apologise sincerely, do NOT argue with what the photo shows and do NOT "
                    "promise a refund, replacement or pickup yourself — our team decides that. "
                    "Ask for the order ID if you don't have it, tell them the team is being "
                    "alerted right now, and stay warm and unhurried. Do not try to sell them "
                    "anything in this reply."),
    },
    {
        "id": "dir_photo_document", "title": "Photo — Document / address / card",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The photo is an invoice, GST certificate, visiting card or a written address.",
        "default": ("Read the details out of the description and USE them — confirm back what "
                    "you understood (name, address, pincode, GST number) in one short line and "
                    "ask them to correct it if anything is wrong. Never guess a digit you were "
                    "not given: if a pincode or number is missing or unreadable, ask for just "
                    "that one thing."),
    },
    # ── Customer-visible text composed in code ────────────────────────────────
    {
        "id": "msg_media_unreadable_en", "title": "Message — Photo could not be read (English)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent when a photo/audio/video cannot be read at all (too blurry, an unsupported "
                 "type, or image reading is switched off). Aria asks them to type instead.",
        "default": ("services.chat_service", "_MEDIA_UNREADABLE_EN"),
    },
    {
        "id": "msg_media_unreadable_hi", "title": "Message — Photo could not be read (Hinglish)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The same message for non-English chats.",
        "default": ("services.chat_service", "_MEDIA_UNREADABLE_HI"),
    },
    {
        "id": "msg_payment_proof_ack", "title": "Message — Payment screenshot received",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent the moment a customer sends a payment screenshot. The chat is flagged "
                 "urgent for the team in code either way.",
        "default": ("services.chat_service", "_PAYMENT_PROOF_ACK"),
    },
    {
        "id": "msg_dup_order_paid", "title": "Message — Same item already ordered AND paid",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The customer's order for this product was already placed and paid recently, so "
                 "a second one is not created. {order_id} is filled in by the server.",
        "placeholders": ["{order_id}"],
        "default": ("services.ai_order_service", "_DUP_ORDER_PAID"),
    },
    {
        "id": "msg_dup_order_unpaid", "title": "Message — Same item already ordered, UNPAID",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The last line of defence behind the 'Asking again for an UNPAID item' rule: the "
                 "order JSON still arrived, so the server refused to duplicate the order and sent "
                 "this instead. {order_id} and {amount} are filled in by the server.",
        "placeholders": ["{order_id}", "{amount}"],
        "default": ("services.ai_order_service", "_DUP_ORDER_UNPAID"),
    },
    {
        "id": "msg_out_of_stock", "title": "Message — Item is out of stock",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent instead of an order confirmation when the item has 0 units in the "
                 "storefront's stock (product_colors.stock_quantity, checked live at the moment "
                 "the order is placed). No order and no payment link is created. {product} is "
                 "filled in by the server.",
        "placeholders": ["{product}"],
        "default": ("services.ai_order_service", "_OUT_OF_STOCK"),
    },
    {
        "id": "msg_bulk_handover_en", "title": "Message — Bulk enquiry sent to the team (English)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent when a customer asks for a bulk quantity of a product that has NO "
                 "wholesale price slab. The Wholesale Agent cannot negotiate without a "
                 "floor, so the chat stops selling and goes to a human. Fixed text on "
                 "purpose — an AI-composed reply here is where an invented rate would "
                 "appear. {qty} and {product} are filled in by the server.",
        "placeholders": ["{qty}", "{product}"],
        "default": ("services.chat_service", "_BULK_HANDOVER_EN"),
    },
    {
        "id": "msg_bulk_handover_hi", "title": "Message — Bulk enquiry sent to the team (Hinglish)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The same message for non-English chats.",
        "placeholders": ["{qty}", "{product}"],
        "default": ("services.chat_service", "_BULK_HANDOVER_HI"),
    },
    {
        "id": "msg_ai_handoff", "title": "Message — AI unavailable",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent verbatim when the AI provider fails, so the chat is never silent.",
        "default": ("services.ai_service", "_AI_HANDOFF_MESSAGE"),
    },
    {
        "id": "msg_support_footer_en", "title": "Message — Contact block (English)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Appended in code to every handoff reply. The phone numbers come from "
                 "the server environment and are added on the line below this one.",
        "default": "📞 Please contact our Sales/dispatch team during office hours Monday to Saturday (11:00 AM to 8:00 PM) on Phone Number 911147186444 Mobile 9355754722 website: www.mtm-store.com Location 👉 https://g.co/kgs/bL2j3v",
    },
    {
        "id": "msg_support_footer_hi", "title": "Message — Contact block (Hinglish)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The same contact block for non-English chats.",
        "default": "📞 Sales/Dispatch team se office hours me baat karein — Monday se Saturday (11:00 AM to 8:00 PM):",
    },
]

_SPEC_BY_ID = {s["id"]: s for s in _BLOCK_SPECS}
_LOOSE_BY_ID = {s["id"]: s for s in _LOOSE_SPECS}

# Admin-authored rules live under a reserved key in the same override store, as an
# ordered list of {id, title, text, enabled}. They are appended AFTER the built-in
# blocks, so a custom rule is the last instruction Aria reads.
_CUSTOM_KEY = "__custom__"
_CUSTOM_PREFIX = "custom:"

# ── Caches ────────────────────────────────────────────────────────────────────
# REENTRANT on purpose: every writer holds this across a read-modify-write, and
# the read half (_read_overrides) takes it again to publish the refreshed cache.
# A plain Lock deadlocks there — and only on the cache-miss path, i.e. exactly
# when another worker has changed the brain, which is the normal case with more
# than one worker.
_lock = threading.RLock()
_default_blocks_cache: Optional[list[dict]] = None   # [{id,title,group,text}]
_overrides_cache: dict = {}
_overrides_version: int = -1


def _load_default_prompt() -> str:
    """Lazy import of the verbatim default prompt (avoids a circular import)."""
    from services.ai_service import _BASE_SYSTEM_PROMPT
    return _BASE_SYSTEM_PROMPT


def _loose_default(spec: dict) -> str:
    """The default text of a non-split block: either a literal, or the constant it
    belongs to, read lazily from its home module."""
    default = spec.get("default") or ""
    if isinstance(default, tuple):
        module_name, attr = default
        try:
            import importlib
            return str(getattr(importlib.import_module(module_name), attr) or "")
        except Exception as exc:
            logger.warning("core_rules: default for %s unreadable (%s)", spec["id"], exc)
            return ""
    return str(default)


def _split_default_blocks() -> list[dict]:
    """Split the default prompt into ordered blocks on their section headings.

    Sequential cursor search: each marker is found at/after the previous block's
    end, so an earlier in-text mention of a later heading can't be mismatched.
    On any failure, returns a single 'full' block so the graph still renders."""
    global _default_blocks_cache
    if _default_blocks_cache is not None:
        return _default_blocks_cache

    prompt = _load_default_prompt()
    try:
        # Locate each marker's start index (in spec order).
        starts: list[tuple[dict, int]] = []
        cursor = 0
        for spec in _BLOCK_SPECS:
            marker = spec["marker"]
            if marker is None:
                starts.append((spec, 0))
                continue
            idx = prompt.find(marker, cursor)
            if idx == -1:
                # Heading not found (prompt changed) — skip this block cleanly.
                logger.warning("core_rules: marker not found, skipping block %s", spec["id"])
                continue
            starts.append((spec, idx))
            cursor = idx + len(marker)

        blocks: list[dict] = []
        for i, (spec, start) in enumerate(starts):
            end = starts[i + 1][1] if i + 1 < len(starts) else len(prompt)
            text = prompt[start:end].strip()
            if text:
                blocks.append({"id": spec["id"], "title": spec["title"],
                               "group": spec["group"], "text": text})
        if not blocks:
            raise ValueError("no blocks parsed")
        _default_blocks_cache = blocks
        return blocks
    except Exception as exc:
        logger.warning("core_rules: prompt split failed (%s) — using single block", exc)
        _default_blocks_cache = [{"id": "full", "title": "Full System Prompt",
                                  "group": "Core", "text": prompt.strip()}]
        return _default_blocks_cache


# ── Override IO (MySQL, version-cached) ───────────────────────────────────────

def _read_overrides() -> dict:
    """Admin edits only. Shape: {block_id: {text?, enabled?}, __custom__: [...]}.

    Re-read whenever the brain version moves, so an edit made on ANY worker is
    live here on the next customer message."""
    global _overrides_cache, _overrides_version
    version = brain_db.current_version()
    if version == _overrides_version:
        return _overrides_cache
    data = brain_db.get_json(CONFIG_KEY, default={})
    if not isinstance(data, dict):
        data = {}
    with _lock:
        _overrides_cache, _overrides_version = data, version
    return data


def _write_overrides(data: dict) -> None:
    global _overrides_cache, _overrides_version
    brain_db.set_json(CONFIG_KEY, data)
    _overrides_cache = data
    _overrides_version = brain_db.current_version()


# ── Public API ────────────────────────────────────────────────────────────────

def _block_from_spec(spec: dict, default_text: str, overrides: dict, kind: str) -> dict:
    ov = overrides.get(spec["id"]) or {}
    edited = isinstance(ov.get("text"), str) and ov["text"].strip() != ""
    required = bool(spec.get("required"))
    enabled = True if required else bool(ov.get("enabled", True))
    return {
        "id": spec["id"],
        "title": spec["title"],
        "group": spec["group"],
        "kind": kind,
        "where": spec.get("where", ""),
        "placeholders": spec.get("placeholders", []),
        "required": required,
        "text": ov["text"] if edited else default_text,
        "default_text": default_text,
        "enabled": enabled,
        "overridden": bool(edited or (not required and ov.get("enabled") is False)),
        "custom": False,
    }


def get_blocks() -> list[dict]:
    """Every block with its effective + default text and override state.

    Each item: {id, title, group, kind, where, required, text (effective),
    default_text, enabled, overridden, custom}. `text` is what actually reaches
    the model."""
    overrides = _read_overrides()
    out: list[dict] = []

    for b in _split_default_blocks():
        spec = _SPEC_BY_ID.get(b["id"], b)
        out.append(_block_from_spec({**spec, "title": b["title"], "group": b["group"]},
                                    b["text"], overrides, KIND_PROMPT))

    # Admin-authored rules, appended last (no default text to revert to — they are
    # deleted rather than reset). A rule stored before groups existed has no
    # "group" key: it was written against the always-on core prompt, so it keeps
    # firing there.
    for c in (overrides.get(_CUSTOM_KEY) or []):
        if not isinstance(c, dict) or not c.get("id"):
            continue
        group = c.get("group") if c.get("group") in ADDABLE_GROUPS else GROUP_CUSTOM
        out.append({
            "id": c["id"],
            "title": (c.get("title") or "Custom rule"),
            "group": group,
            # Only a core custom rule joins the always-on prompt; a branch rule is
            # a directive, so assemble_core_prompt() leaves it out and it reaches
            # the model solely from its branch's own call site.
            "kind": KIND_PROMPT if group == GROUP_CUSTOM else KIND_DIRECTIVE,
            "where": _CUSTOM_WHERE.get(group, _CUSTOM_WHERE[GROUP_CUSTOM]),
            "placeholders": [],
            "required": False,
            "text": c.get("text") or "",
            "default_text": "",
            "enabled": bool(c.get("enabled", True)),
            "overridden": True,
            "custom": True,
        })

    for spec in _LOOSE_SPECS:
        out.append(_block_from_spec(spec, _loose_default(spec), overrides,
                                    spec.get("kind", KIND_DIRECTIVE)))
    return out


def get_block(block_id: str) -> Optional[dict]:
    return next((b for b in get_blocks() if b["id"] == block_id), None)


def text_for(block_id: str, **substitutions) -> str:
    """The EFFECTIVE text of one block — what the call site should actually use.

    Returns "" when the block is switched off, so a disabled directive simply
    isn't appended. Never raises: on any failure it falls back to the block's
    default text, because a chat reply must not depend on this store."""
    try:
        block = get_block(block_id)
        if block is None:
            logger.warning("core_rules.text_for: unknown block %r", block_id)
            return ""
        if not block["enabled"]:
            return ""
        value = block["text"] or ""
    except Exception as exc:
        spec = _LOOSE_BY_ID.get(block_id)
        logger.warning("core_rules.text_for(%s) failed (%s) — using default", block_id, exc)
        value = _loose_default(spec) if spec else ""
    if substitutions:
        try:
            return value.format(**substitutions)
        except Exception:
            return value            # an admin typo in a placeholder must not crash
    return value


def blocks_in_group(group: str) -> list[dict]:
    """Every block filed under `group`, built-ins first then admin-authored ones.
    Never raises — the Brain Map must render even if the store is unreachable."""
    try:
        return [b for b in get_blocks() if b["group"] == group]
    except Exception as exc:
        logger.warning("core_rules.blocks_in_group(%s) failed (%s)", group, exc)
        return []


def custom_texts(group: str) -> list[str]:
    """The effective text of every ENABLED admin-authored rule in `group`, in the
    order they were added.

    This is how a branch grows without a deploy: the built-in blocks of a branch are
    read by id at their exact position in the context (order matters — the wholesale
    quote sits between two of them), and whatever the admin has added is appended
    after them by the call site. Never raises: a reply must not depend on this."""
    try:
        return [b["text"].strip() for b in get_blocks()
                if b.get("custom") and b["group"] == group
                and b["enabled"] and (b["text"] or "").strip()]
    except Exception as exc:
        logger.warning("core_rules.custom_texts(%s) failed (%s)", group, exc)
        return []


def set_block(block_id: str, text: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[dict]:
    """Create/update the override for a block. `text=""` clears the text override
    (reverts to default text) while keeping any enabled flag. Returns the updated
    block dict, or None if the id is unknown."""
    if block_id.startswith(_CUSTOM_PREFIX):
        return _set_custom_block(block_id, text=text, enabled=enabled)
    known = block_id in _SPEC_BY_ID or block_id in _LOOSE_BY_ID or block_id == "full"
    if not known:
        return None
    # Required blocks (the helper-LLM prompts) can be edited but never switched off.
    if enabled is False and bool((_LOOSE_BY_ID.get(block_id) or {}).get("required")):
        enabled = None
    with _lock:
        overrides = dict(_read_overrides())
        entry = dict(overrides.get(block_id) or {})
        if text is not None:
            if text.strip() == "":
                entry.pop("text", None)
            else:
                entry["text"] = text
        if enabled is not None:
            if enabled:
                entry.pop("enabled", None)   # default is enabled — store only the off state
            else:
                entry["enabled"] = False
        if entry:
            overrides[block_id] = entry
        else:
            overrides.pop(block_id, None)
        _write_overrides(overrides)
    return get_block(block_id)


def _set_custom_block(block_id: str, text: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[dict]:
    """Update an admin-authored rule in place. Unlike the built-in blocks an empty
    `text` is NOT a 'revert to default' signal (there is no default), so it is
    ignored — clearing a custom rule is done by deleting it."""
    with _lock:
        overrides = dict(_read_overrides())
        customs = [dict(c) for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        hit = next((c for c in customs if c.get("id") == block_id), None)
        if hit is None:
            return None
        if text is not None and text.strip() != "":
            hit["text"] = text
        if enabled is not None:
            hit["enabled"] = bool(enabled)
        overrides[_CUSTOM_KEY] = customs
        _write_overrides(overrides)
    return get_block(block_id)


def add_block(title: str, text: str, group: Optional[str] = None) -> Optional[dict]:
    """Append a brand-new admin-authored rule to `group` (default: the always-on
    core prompt). Returns the new block, or None when the text is empty or the
    group is not one an admin may file a rule under."""
    text = (text or "").strip()
    if not text:
        return None
    group = group or GROUP_CUSTOM
    if group not in ADDABLE_GROUPS:
        return None
    title = (title or "").strip() or "Custom rule"
    block_id = f"{_CUSTOM_PREFIX}{uuid.uuid4().hex[:12]}"
    with _lock:
        overrides = dict(_read_overrides())
        customs = [dict(c) for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        customs.append({"id": block_id, "title": title[:80], "text": text,
                        "enabled": True, "group": group})
        overrides[_CUSTOM_KEY] = customs
        _write_overrides(overrides)
    return get_block(block_id)


def delete_block(block_id: str) -> bool:
    """Remove an admin-authored rule. Built-in blocks can't be deleted (use
    `set_block(enabled=False)` to switch one off, or `reset_block` to revert it)."""
    if not block_id.startswith(_CUSTOM_PREFIX):
        return False
    with _lock:
        overrides = dict(_read_overrides())
        customs = [c for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        kept = [c for c in customs if c.get("id") != block_id]
        if len(kept) == len(customs):
            return False
        if kept:
            overrides[_CUSTOM_KEY] = kept
        else:
            overrides.pop(_CUSTOM_KEY, None)
        _write_overrides(overrides)
    return True


def reset_block(block_id: str) -> bool:
    """Drop any override for a block — revert to the hardcoded default."""
    with _lock:
        overrides = dict(_read_overrides())
        if block_id not in overrides:
            return False
        overrides.pop(block_id, None)
        _write_overrides(overrides)
    return True


def reset_all() -> None:
    with _lock:
        _write_overrides({})


def assemble_core_prompt() -> str:
    """The effective core prompt = enabled Layer-1 blocks (with overrides applied),
    joined like the original. Returns the DEFAULT prompt verbatim when there are no
    overrides at all — so the live agent is unchanged until an admin edits.

    Directives, machinery and message blocks are deliberately NOT joined here:
    each fires at its own call site."""
    overrides = _read_overrides()
    if not overrides:
        return _load_default_prompt()
    parts = [b["text"] for b in get_blocks()
             if b["kind"] == KIND_PROMPT and b["enabled"] and (b["text"] or "").strip()]
    return "\n\n".join(parts) if parts else _load_default_prompt()


def stats() -> dict:
    blocks = get_blocks()
    by_kind: dict[str, int] = {}
    by_group: dict[str, int] = {}
    for b in blocks:
        by_kind[b["kind"]] = by_kind.get(b["kind"], 0) + 1
        by_group[b["group"]] = by_group.get(b["group"], 0) + 1
    main = [b for b in blocks if b["group"] not in BRANCH_GROUPS]
    return {
        # `count` is what the Core Rules hub shows, so it excludes the blocks the
        # map draws as their own branch — otherwise they'd be counted twice.
        "count": len(main),
        "total": len(blocks),
        "overridden": sum(1 for b in main if b["overridden"]),
        "disabled": sum(1 for b in main if not b["enabled"]),
        "custom": sum(1 for b in main if b.get("custom")),
        "by_kind": by_kind,
        "by_group": by_group,
        "storage": STORAGE,
    }
