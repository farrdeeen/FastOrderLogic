# Calling module — architecture map

Written **before** implementation, from an inspection of the live repo. It records
what already exists, what the calling module reuses, and what it adds.

---

## 1. What the inspection found

| # | Asked for | What is actually in this repo | Calling module does |
|---|---|---|---|
| 1 | Repo structure | `backend/` FastAPI (routes/ + services/, no Alembic, MySQL via SQLAlchemy Core `text()`), `frontend/` Vite + React 19 + MUI, **no react-router** — one `activePage` string in `App.jsx` | Adds `services/calling/`, `routes/calling.py`, `frontend/src/calling/` |
| 2 | Chat/AI services | `services/chat_service.py` (`handle_inbound_message`, 1258-line WhatsApp orchestrator), `services/ai_service.py` | **Not touched.** The voice agent is its own loop; it shares the *brain*, not the orchestrator |
| 3 | OpenAI config / wallet | **There is no OpenAI.** The LLM is **OpenRouter** — `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` / `OPENROUTER_ENABLED`, read in `services/ai_service.py:13-16` | Reuses those same module constants. No second key, no second wallet |
| 4 | RAG / knowledge | `services/customer_rag.py` (`retrieve_knowledge`, `build_rag_context`), backed by `services/brain_db.py` (MySQL `brain_entries`/`brain_config`) — ChromaDB was removed | `adapters.KnowledgeAdapter` calls them directly |
| 5 | Customer lookup | `services/customer_rag.get_customer_context(db, phone)`; identity is split across `customer` + `offline_customer`, resolved by phone tail | `adapters.CustomerAdapter` |
| 6 | **Order service** | `services/order_status_service.py` — `find_orders_by_phone`, `find_order_by_id`, `build_order_facts_for_phone/_id`; `services/ai_order_service.place_ai_order` for creation | `adapters.ExistingOrderServiceAdapter` — a pass-through, **zero re-implemented order logic** |
| 7 | Delivery API | `order_status_service.fetch_delhivery_status` (+ `routes/delhivery.py`) | Reached through `fetch_tracking_status` |
| 8 | Ekart API | `order_status_service.fetch_ekart_status` → `routes.ekart.track_shipment` | Same |
| 9 | `shop_now` template | `services/whatsapp_service.send_shop_now_template` + the param builders in `routes/chat.py` (`_resolve_catalogue_product`, `_shop_now_image_url`, `_shop_now_fields`) | `adapters.WhatsAppAdapter` imports those four. The preview/params cannot drift from the chat sidebar's |
| 10 | Auth / users | Clerk JWT — `auth/clerk_auth.py` (`get_current_user`, `require_page`, `require_feature`), page ids in `services/access_control.py` mirrored in `frontend/src/auth/accessControl.js` | Adds one page id, `calling`, to **both** files. A page id missing from the frontend map is not merely ungated — it is unreachable |
| 11 | DB conventions | No migration runner. Every feature ships a `CREATE TABLE IF NOT EXISTS` `ensure_schema()` behind a `threading.Lock` (`services/brain_db.py`, `services/marketing/store.py`) **plus** a documentation-only `.sql` in `backend/migrations/` | Same: `services/calling/store.ensure_schema()` + `migrations/2026-08-29_add_calling.sql` |
| 12 | Frontend routing | `activePage` state, lazy `import()` per heavy page, `<Fade mountOnEnter unmountOnExit>`, nav item in `components/NavDrawer.jsx` | Same, `activePage === "calling"` |

### Two facts that shape everything below

**A. Gunicorn runs `--workers 2`.** An in-process broadcast reaches roughly half
the browsers. Every live feature here already solved this the same way: state in
MySQL, and the websocket carries only a **version number** that tells clients to
refetch over authenticated REST (`routes/marketing.py:75-115`). Call state is
therefore **MySQL-authoritative**, and first-answer-wins is a conditional `UPDATE`
whose `rowcount` decides the winner. Nothing depends on which worker you hit.

**B. Apache needs a `ProxyPass` per websocket path — on the host *and* the VM.**
So `/calling/ws` will 404 until that is added, exactly as `/marketing/ws` does
today. The client therefore treats the socket as an accelerator and **polls
`/calling/version` as the correct-but-slower fallback**. The module is fully
functional before any Apache change.

---

## 2. Three layers

```
┌─ TELEPHONY ──────────────────────────────────────────────┐
│  TestCallProvider   (Phase 1 — no SIM, no Asterisk)      │
│  AsteriskCallProvider  (Phase 2, behind the same ABC)    │
└────────────────────────┬─────────────────────────────────┘
                         │  CallProvider ABC (provider.py)
┌─ CALLING / REALTIME ────▼─────────────────────────────────┐
│  store.py    calls · call_events · calling_devices ·      │
│              calling_integrations   (MySQL = the truth)   │
│  routes/calling.py   REST + /calling/ws version nudge     │
└────────────────────────┬─────────────────────────────────┘
                         │  adapters.py  (one-way, read-only imports)
┌─ AI / BUSINESS (EXISTING — unchanged) ───▼────────────────┐
│  ai_service · customer_rag · brain_db · product_catalogue │
│  order_status_service · ai_order_service                  │
│  delhivery / ekart · whatsapp_service.send_shop_now       │
└──────────────────────────────────────────────────────────┘
```

`adapters.py` is the **only** file in the module that imports existing services,
and it only ever calls them. Delete `services/calling/` and `routes/calling.py`,
drop the four tables, remove one `include_router` line — the chat product is
untouched.

---

## 3. Voice engine — the one forced deviation

The spec says "use the existing OpenAI API configuration". **This project has no
OpenAI account.** Its LLM wallet is OpenRouter, and OpenRouter has no realtime
speech-to-speech endpoint. Standing up an OpenAI Realtime session would mean a
second, unrelated billing relationship — which the spec forbids.

So Phase 1 splits the pipeline at the browser boundary:

| Concern | Where it runs | Why |
|---|---|---|
| Speech in | Browser `SpeechRecognition` (streaming, interim results) | Free, no key, real streaming |
| Barge-in / silence / turn-taking | Browser — `speechSynthesis.cancel()` on interim speech | Native, sub-100 ms |
| Reasoning + tools | Server, **OpenRouter, existing key** | Same wallet, same brain |
| Speech out | Browser `speechSynthesis` | Free, interruptible |

This is not a "record → STT → LLM → TTS → wait" batch pipeline: recognition and
synthesis both stream, and interruption is immediate. The LLM turn is the only
round trip, and it is measured (`ai_response_latency_ms`).

When Asterisk lands, `AsteriskCallProvider` owns the audio path and the same
`agent.py` turn function is fed from it. **`agent.py`, `tools.py`, `store.py` and
every REST/WS contract stay as they are.**

---

## 4. Four tables, not nine

The spec lists nine. This repo's own marketing suite collapsed six into one and
documents why (`services/marketing/store.py:1-30`). Following that convention,
every field the spec named is kept — the containers are fewer:

| Table | Absorbs | Rationale |
|---|---|---|
| `calls` | `calls` + `call_recordings` + `call_latency_metrics` | Both are strictly 1:1 with a call |
| `call_events` | `call_events` + `call_transcripts` + `call_devices` | Append-only log: transcript lines, tool calls, per-device ring/silence/answer, takeover, latency marks, WhatsApp sends. One live feed **and** the history |
| `calling_devices` | `calling_devices` | Staff presence |
| `calling_integrations` | `calling_gateways` + `asterisk_integrations` | Same shape, same screen; secrets Fernet-encrypted via the existing `services/marketing/crypto.py`. Heartbeat telemetry (signal, battery, operator…) is a JSON column — it is device *state*, not schema |

`transcript_path` is deliberately **not** implemented: the transcript is the
`call_events` rows. A file would be a second copy that can disagree with the
first.

---

## 5. Call state machine

```
                    ┌──────────────────────────── DECLINED
                    │  (all eligible devices declined)
INCOMING ──► AI_ANSWERING ──► AI_ACTIVE ──► HUMAN_REQUESTED ──► HUMAN_RINGING
    │             │               │                                  │
    │             │               │            ┌───── first atomic answer wins
    │             │               │            ▼
    │             │               └──────► HUMAN_ACTIVE ──► ENDED
    │             │                                            ▲
    │             └──► FAILED ─────────────────────────────────┘
    └──► MISSED (nobody, no AI)                          DISCONNECTED
```

Terminal: `ENDED`, `MISSED`, `DECLINED`, `FAILED`, `DISCONNECTED`.
`TRANSFERRED` is reserved for the Asterisk phase and is accepted by the table but
never produced by `TestCallProvider`.

Every transition goes through `store.transition(call_id, frm, to)`, which is a
single `UPDATE … WHERE id = :id AND status IN (:frm)`. `rowcount == 1` means you
won; `0` means somebody else already moved it. That is the whole of
first-answer-wins and the whole of single-takeover — no locks, no leader
election, correct across workers and across processes.

**SILENCE is not DECLINE.** Silence writes a `device_silenced` event for one
device and changes nothing about the call. Decline writes `device_declined`; the
call only moves to `DECLINED` when no eligible device is left.

---

## 6. Reuse contract (`adapters.py`)

| Voice tool | Existing function called | New logic |
|---|---|---|
| `find_customer_by_phone` | `customer_rag.get_customer_context` | none |
| `get_customer_history` | `customer_rag.get_customer_context` | none |
| `find_orders_by_customer` | `order_status_service.find_orders_by_phone` | none |
| `find_order_by_id` | `order_status_service.find_order_by_id` | none |
| `get_delivery_tracking` / `get_ekart_tracking` | `order_status_service.fetch_tracking_status` (routes by `orders.courier_partner`) | none |
| `search_products` | `product_catalogue.search_products` | none |
| `get_product_details` | `product_catalogue` + `ai_service.resolve_product_semantic` | none |
| `search_knowledge` | `customer_rag.retrieve_knowledge` | none |
| `send_whatsapp_shop_now` | `routes.chat._resolve_catalogue_product/_shop_now_image_url/_shop_now_fields` + `whatsapp_service.send_shop_now_template` | none |
| *(adapter only, not armed)* `create_order` | `ai_order_service.place_ai_order` | none |

`create_order` is exposed on the adapter but **off in the default agent config**.
Placing a real, billable order from a synthesised voice call on the first
milestone is not something to switch on by deploy; it is one checkbox in
`/calling` → Agents.

---

## 7. Files

**New** — `backend/services/calling/{__init__,store,provider,adapters,agent}.py`,
`backend/routes/calling.py`, `backend/migrations/2026-08-29_add_calling.sql`,
`backend/tests/test_calling.py`,
`frontend/src/calling/{CallingPage.jsx,callingApi.js,useCallingLive.js,TestCallPanel.jsx}`.

**Modified (additive only)** — `backend/main.py` (one import + one
`include_router`), `backend/services/access_control.py` (+`calling` page id),
`frontend/src/auth/accessControl.js` (+`calling` page id), `frontend/src/App.jsx`
(one lazy import + one `<Fade>`), `frontend/src/components/NavDrawer.jsx` (one
menu item).

**Deliberately untouched** — `services/chat_service.py`, `services/ai_service.py`,
`services/ai_order_service.py`, `services/whatsapp_service.py`,
`services/customer_rag.py`, `services/order_status_service.py`,
`services/brain_db.py`, `routes/chat.py`, `routes/webhook.py`, `routes/orders.py`,
`routes/delhivery.py`, `routes/ekart.py`, `auth/clerk_auth.py`, and every
existing table.
