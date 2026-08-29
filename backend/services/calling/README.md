# Calling module — handover

Phase 1 (TEST MODE) is complete and verified against the live database.
Asterisk and the Android SIM Gateway are steps 19–20 and are deliberately not
built; their configuration surface, API and provider seam are.

---

## 1. Architecture

See `ARCHITECTURE.md` beside this file for the full map. In brief:

```
  ┌──────────────────── EXISTING (untouched) ────────────────────┐
  │ Chat / WhatsApp → chat_service → ai_service → brain_db (RAG) │
  │                       ↓                                       │
  │  customer_rag · order_status_service · ai_order_service ·     │
  │  courier_tracking (Delhivery|Ekart) · whatsapp_service        │
  └───────────────────────────▲───────────────────────────────────┘
                              │ services/calling/adapters.py
                              │ (the ONLY file that imports the above)
  ┌───────────────────────────┴───────────────────────────────────┐
  │ CALLING            store.py  ← MySQL is the authoritative state│
  │                    agent.py  ← tool loop on the existing wallet│
  │                    routes/calling.py  REST + /calling/ws       │
  └───────────────────────────▲───────────────────────────────────┘
                              │ provider.py — CallProvider ABC
  ┌───────────────────────────┴───────────────────────────────────┐
  │ TELEPHONY   TestCallProvider (now) │ AsteriskCallProvider (later)│
  └───────────────────────────────────────────────────────────────┘
```

Delete `services/calling/`, `routes/calling.py`, `frontend/src/calling/`, the two
`include_router` lines and the four tables — the chat/WhatsApp product is
unaffected. That is the disable path.

## 2. Files created

| Path | What |
|---|---|
| `backend/services/calling/ARCHITECTURE.md` | The architecture map, written before implementation |
| `backend/services/calling/README.md` | This handover |
| `backend/services/calling/__init__.py` | Package marker |
| `backend/services/calling/store.py` | Four tables, state machine, atomic transitions, version stamp |
| `backend/services/calling/provider.py` | `CallProvider` ABC, `TestCallProvider`, test scenarios |
| `backend/services/calling/adapters.py` | The reuse layer — the only file importing existing services |
| `backend/services/calling/agent.py` | Tool schemas, tool dispatch, LLM turn, summary, live context |
| `backend/routes/calling.py` | 30 endpoints + the websocket |
| `backend/migrations/2026-08-29_add_calling.sql` | Documentation-only DDL (see §5) |
| `backend/tests/test_calling.py` | 13 fully-local checks |
| `frontend/src/calling/CallingPage.jsx` | Live · History · Integrations · Agents · Settings |
| `frontend/src/calling/LiveCallPanel.jsx` | Handset + monitor + takeover for one active call |
| `frontend/src/calling/callingApi.js` | API wrappers |
| `frontend/src/calling/useCallingLive.js` | Shared version subscription (socket + poll fallback) |
| `frontend/src/calling/voice.js` | Speech in/out, barge-in, ringtone, recorder |

## 3. Files modified — all additive

| File | Change |
|---|---|
| `backend/main.py` | 2 imports, 2 `include_router`, 1 guarded startup block |
| `backend/services/access_control.py` | `calling` page id + aliases + manager tier |
| `frontend/src/App.jsx` | 1 lazy import, 1 page title, 1 `<Fade>`, 1 deep-link line |
| `frontend/src/auth/accessControl.js` | Twin of the backend page id change |
| `frontend/src/components/NavDrawer.jsx` | 1 icon import, 1 menu item |

## 4. Intentionally untouched

`services/chat_service.py`, `services/ai_service.py`, `services/ai_order_service.py`,
`services/whatsapp_service.py`, `services/customer_rag.py`,
`services/order_status_service.py`, `services/courier_tracking.py`,
`services/brain_db.py`, `services/product_catalogue.py`, `routes/chat.py`,
`routes/chat_router.py`, `routes/webhook.py`, `routes/orders.py`,
`routes/delhivery.py`, `routes/ekart.py`, `routes/knowledge.py`,
`auth/clerk_auth.py`, every existing table, every existing endpoint path.

## 5. Database migrations

`backend/migrations/2026-08-29_add_calling.sql` — four new tables, no ALTER on
anything existing. Following this repo's convention, `store.ensure_schema()` runs
the same `CREATE TABLE IF NOT EXISTS` behind a lock on boot, so the feature
self-provisions; the `.sql` is for review.

> **The repo's root `.gitignore` ignores `*.sql`.** Every existing migration is
> in the index because it was force-added. Do the same or the file is lost:
> `git add -f backend/migrations/2026-08-29_add_calling.sql`

Tables: `calls`, `call_events`, `calling_devices`, `calling_integrations`.
Nine were sketched; three pairs fold 1:1 (recording and latency are columns on
`calls`; transcripts and per-device ring state are `call_events` rows; gateways
and Asterisk share one shape). Every field named in the brief is kept.

## 6. API

All browser endpoints are behind `require_page("calling")` (manager and above).

**Live** — `GET /calling/live` · `GET /calling/version` · `POST /calling/test-call`
`{scenario}`
**Call** — `POST /calling/calls/{id}/answer-ai` · `.../say` `{text, speaker}` ·
`.../request-human` · `.../answer` `{device_id}` · `.../silence` · `.../decline` ·
`.../takeover` `{device_id, reason}` · `.../return-to-ai` · `.../end`
**Read** — `GET /calling/calls` (filters: date_from, date_to, phone, customer,
handled_by, outcome, answered, takeover, with_order, mode) ·
`GET /calling/calls/{id}` · `GET /calling/calls/{id}/events?after=`
**Recording** — `POST /calling/calls/{id}/recording` (multipart) ·
`GET /calling/calls/{id}/recording[?download=1]`
**Presence** — `POST /calling/devices/{register,heartbeat,unregister}` · `GET /calling/devices`
**Config** — `GET|PUT /calling/agent` · `GET /calling/integrations` ·
`POST /calling/integrations/{gateways,asterisk}` ·
`DELETE /calling/integrations/{id}` · `POST /calling/integrations/{id}/test`
**Telemetry** — `GET /calling/latency?days=`
**Gateway device** (shared secret, no Clerk) — `POST /calling/gateways/register` ·
`POST /calling/gateways/heartbeat`

Answer and takeover return **409 `REJECTED_ALREADY_ANSWERED`** to every loser.

## 7. WebSocket

`ws(s)://<api>/calling/ws` — unauthenticated, and carries exactly one thing:

```json
{"type": "calling_connected", "version": 12345}
{"type": "calling_changed",   "version": 12346}
```

`version` is `MAX(call_events.id)`. On a bump the client refetches through the
authenticated REST endpoints. The named events from the brief
(`call.incoming`, `call.ai_answered`, `call.transcript`, `call.tool_call`,
`call.human_takeover`, `call.device_ringing`, `call.device_silenced`,
`call.device_answered`, `call.recording_ready`, `gateway.status_changed`, …) are
`call_events.event_type` rows delivered by `GET /calling/calls/{id}/events?after=`,
not socket frames — because a socket frame is lost when the browser is on the
other gunicorn worker, and a row never is.

**Apache needs a `ProxyPass` for this path on the host AND on the VM.** Until it
has one the socket 404s and every client falls back to polling `/calling/version`
every 2 s, which is correct — just two seconds slower.

## 8. Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | already set | **Reused.** The existing wallet. No new key |
| `MKT_SECRET_KEY` | to save gateway/Asterisk passwords | **Reused** from marketing. Without it those saves return a 503 explaining the fix — never a plaintext password |
| `CALLING_GATEWAY_TOKEN` | for the Android gateway only | Shared secret for `/calling/gateways/*` |
| `CALL_RECORDING_ROOT` | no | Default `backend/storage/calls` |
| `CALL_RECORDING_MAX_BYTES` | no | Default 40 MB |
| *(none — `imageio-ffmpeg` in requirements.txt)* | — | Ships the static ffmpeg used to convert recordings. The VM has no system ffmpeg and no sudo to install one, so the binary rides in with `pip install -r requirements.txt` |
| `CALLING_WATCH_SECONDS` | no | Cross-worker version poll, default 1.5 s |

Nothing else needs an `.env` edit — gateways, Asterisk and the agent are all
configured in the UI.

## 9. Running TEST MODE

Nothing to enable. `TestCallProvider` is the active provider whenever no Asterisk
integration is configured. Deploy, open **Calling**, and the header reads
`TEST MODE — simulated calls, no SIM`.

Use Chrome or Edge: speech recognition is a Chromium feature. Everything else
(transcript, tools, ringing, takeover, recording, history) works in any browser —
you type the caller's lines instead of speaking them.

## 10. Making a test AI call

1. Open **Calling → Live**. Leave the toggle on **AVAILABLE**.
2. Pick a test caller — Test Customer · Unknown Customer · Order Status Customer ·
   Order Status via Order ID · Product Inquiry Customer · WhatsApp Customer.
   The scenario chooses the *number*, not the answers: `Order Status Customer`
   uses a number that really has an order, so the order service really finds it.
3. **START TEST CALL**. The AI answers by itself and greets the caller.
4. **Start mic** and talk, or type in the box. Interrupt the AI mid-sentence —
   it stops.
5. The right-hand panel is what any other staff member sees: live transcript,
   every tool call and its latency.

## 11. Human takeover

**TAKE OVER CALL** on an AI-held call. The server moves `AI_ACTIVE → HUMAN_ACTIVE`
with one conditional `UPDATE`; if two people click together, exactly one gets 200
and the other 409. The winner immediately receives the AI's transcript, detected
intent, current product and current order.

The AI stops because `/say` refuses to run the agent unless the status is
`AI_ACTIVE` — there is no second switch that could be left on. The customer is
never disconnected. **Return to AI** hands it back, and the AI resumes with the
human's turns already in its context.

`Ring all staff` instead moves the call to `HUMAN_RINGING` and rings every
AVAILABLE device. **Silence** stops the ringtone on *that device only*; the call
keeps ringing everywhere else. **Decline** is per-device, and the call only dies
when no device is left.

## 12. Recordings

`{CALL_RECORDING_ROOT}/{YYYY}/{MM}/{CALL_ID}/recording.webm` — the layout
Asterisk recordings will land in unchanged. The database stores only path, bytes,
mime, duration and a SHA-256.

**There is no public recording URL.** The file sits outside the `/media` tree
precisely so nothing can serve it anonymously; playback goes through
`GET /calling/calls/{id}/recording` behind the page gate, and every access writes
an `audit.recording_access` row.

## 13. Transcripts

`call_events` rows with `event_type='transcript'` — no file, and no separate
table. A second copy is a second thing that can disagree with the first.

## 14. How the existing AI knowledge is reused

`adapters.KnowledgeAdapter` → `customer_rag.retrieve_knowledge` and
`ai_service.build_system_prompt()`, which read `brain_db` — the MySQL tables the
Brain Map edits. There is no second knowledge base and no second index: an edit
made in **Knowledge** is live for the voice agent within a second, for the same
reason it is live for the chat bot. The voice agent adds only channel rules
("you are on a phone call, keep it to two sentences"), which are editable in
**Calling → Agents**.

## 15. How the existing ORDER SERVICE is reused

`adapters.ExistingOrderServiceAdapter` is a pass-through to
`services/order_status_service.py` and `services/ai_order_service.py`. Chat and
voice call the same functions; the only difference is the channel. Verified live:
the AI's `find_orders_by_customer` tool returned a real order id from the real
`orders` table.

`create_order` wraps `place_ai_order` with all of its validation, dedup and
pricing intact — and is **off in the default agent config**. Arm it in
**Calling → Agents** when you want voice to place billable orders.

## 16. How the existing WhatsApp `shop_now` is reused

`adapters.WhatsAppAdapter` imports `routes.chat._resolve_catalogue_product`,
`_shop_now_image_url` and `_shop_now_fields` — the same builders the chat
sidebar uses — and then `whatsapp_service.send_shop_now_template`. The message a
voice call sends is byte-identical to the one staff send by hand, including the
product + delivery price arithmetic.

The agent must read the number back and get a yes first. A `{"status":"skipped"}`
response (missing credentials) is reported as a **failure**, so the AI can never
tell a customer it sent something that never left. The send is logged as a
`call.whatsapp_sent` event carrying number, product, template, time and status.

## 17. Delivery / Ekart tracking

`adapters.TrackingAdapter` → `order_status_service.fetch_tracking_status`, which
routes on `orders.courier_partner`. Delhivery and Ekart responses are already
flattened to the same keys upstream, so the agent does not care who shipped it.

When the courier does not answer, the tool result is
`shipment_status: TRACKING_UNAVAILABLE` plus an explicit instruction to say so —
and no location field at all, so there is nothing to hallucinate from. Verified
live: the AI said *"the courier's tracking system is temporarily unavailable"*
rather than inventing a hub.

## 18. Configuring an Android SIM Gateway

**Calling → Integrations → ADD SIM GATEWAY**: name, gateway id, host, port, API
username/password, SIP username/password/server/port, protocol (UDP/TCP/TLS),
notes, enabled. Required fields are validated server-side; passwords are Fernet-
encrypted into `secret_enc` and are never returned to the browser.

The gateway is a **separate office device**, not a staff phone. Staff log in from
anywhere and never need the SIM.

## 19. Configuring Asterisk

**Calling → Integrations → ASTERISK CONNECTION**: name, host, ARI port/username/
password, optional AMI host/port/username/password, SIP transport, SIP domain,
RTP port range, external host, internal network, enabled. **TEST CONNECTION**
opens a TCP connection and says so honestly — it proves the host answers on that
port, not that the credentials are right.

Nothing about Asterisk is hard-coded. When `AsteriskCallProvider` is written, it
reads this row.

## 20. Gateway API specification

```
POST /calling/gateways/register        X-Gateway-Token: <CALLING_GATEWAY_TOKEN>
  {gateway_id, device_name, platform, app_version, local_ip, capabilities[]}
  → 200 {ok, integration_id, heartbeat_seconds: 15}
  → 404 if gateway_id was not created in the UI first   ← deliberate: a token
        holder must not be able to add a phone line to the system
  → 401 on a bad token

POST /calling/gateways/heartbeat       X-Gateway-Token: <CALLING_GATEWAY_TOKEN>
  {gateway_id, status, sim_present, operator, network_type, signal_dbm,
   signal_level, registration_status, wifi_dbm, battery_level, charging,
   sip_state, error}
  → 200 {ok, next_heartbeat_seconds: 15}
```

These values are the **only** signal numbers the UI ever renders. With no
gateway the panel says `TEST MODE — no real SIM signal to report`; it does not
draw bars from nothing.

## 21. Asterisk integration specification (Phase 2)

Implement `AsteriskCallProvider(CallProvider)` in `services/calling/provider.py`:
`start_inbound_call()` (called from an ARI StasisStart webhook),
`hangup(call_id, reason)`, and `capabilities()` returning
`server_audio: True, recording: "server", real_signal: True`. Point
`provider._PROVIDER` at it when an enabled `asterisk` integration exists.

Everything above the seam is already correct for it: the state machine, ringing,
takeover, transcripts, tools, history and latency have no idea where audio comes
from. Only `frontend/src/calling/voice.js` is replaced, by a WebRTC leg.

## 22. Test results

**Unit — 13/13** (`python tests/test_calling.py`, no DB, no network):
first-answer-wins, single-winner takeover, illegal transitions refused, stage
timestamps, state machine closed with no stuck states, silence≠decline,
untracked shipment yields no location, skipped WhatsApp not reported as sent,
invalid number refused, percentiles absent when unmeasured, page id reachable and
manager-gated, `create_order` not armed.

**Existing suite — 28/28** unchanged. **Frontend** `npm run build` clean, eslint
clean; `CallingPage` is its own 40.9 kB lazy chunk (12.9 kB gz) — the main bundle
did not grow.

**End-to-end against the live database — 41/41 + 15/15**, real OpenRouter tool
calling, real order service, real courier routing, no WhatsApp sent, all test
rows removed afterwards. Highlights:

- Caller identified from the real customer tables; order found by the real order
  service; the AI reported tracking unavailable instead of inventing a location.
- 3 devices answered simultaneously → codes `[200, 409, 409]`, losers told
  `REJECTED_ALREADY_ANSWERED`.
- Silencing one device left the other two ringing.
- 2 simultaneous takeovers → `[200, 409]`; customer stayed connected; the AI went
  silent; the human's line was recorded.
- Recording uploaded, played back through the authenticated endpoint, DB held
  path + checksum only; both takeover and recording access appear in the audit log.
- Gateway secret round-tripped: ciphertext in the DB, plaintext never in any API
  response; real heartbeat telemetry surfaced; the panel left TEST MODE.

> One real bug was found and fixed by this run: `customer` and `offline_customer`
> carry different collations, so the original `UNION` lookup failed with
> *Illegal mix of collations*. It is now two queries.

## 23. Latency test results — measured, not estimated

From the live run (`GET /calling/latency`):

| Stage | Measured |
|---|---|
| AI response (tool-using turn) | **3848 ms** (p50 = p95 = max, n=1) |
| `find_orders_by_customer` (order service + Ekart) | **556 ms** |
| Incoming → AI answering | < 50 ms |
| Ring → first device ringing | < 50 ms |

A turn that calls a tool costs **two** OpenRouter round trips (decide, then
compose) plus the tool itself. 3.8 s is usable but noticeably slow for a phone
conversation — see §24.

Every number in the dashboard is a wall-clock measurement. A stage with no
samples shows `—`, never a plausible-looking value.

## 24. Known limitations

1. **~3.8 s AI turn when a tool is involved.** Two LLM round trips on
   `openai/gpt-4o-mini`. Cheapest fixes, in order: a faster model for the calling
   agent only, dropping `max_tool_rounds` to 1, or pre-loading order facts into
   the prompt for `order_status` calls so the first turn already has them.
2. **No server-side speech-to-speech.** This project's wallet is OpenRouter,
   which has no realtime audio endpoint; the browser's engines carry the audio.
   Real streaming and barge-in, but Chromium-only for recognition, and it is the
   part Asterisk replaces.
3. **The recording captures the caller's microphone only.** A page cannot capture
   its own synthesised speech. The AI's every word is in the transcript. Asterisk
   will record both legs into the same path.
4. **`/calling/ws` needs an Apache `ProxyPass` on the host and the VM.** Until
   then all clients poll `/calling/version` every 2 s — correct, ~2 s slower.
5. **`MKT_SECRET_KEY` must be set** to save gateway/Asterisk passwords. Without
   it those two saves return 503 with the fix; nothing else is affected.
6. **`create_order` is off by default** — deliberate, see §15.
7. **Percentiles are nearest-rank** over small samples; with n=1 P50 = P99 = max.
8. **Presence has a 45 s staleness window** (15 s heartbeat). A browser killed
   mid-ring keeps the call ringing for up to 45 s before dropping out.
9. **Rate limits are per gunicorn worker**, so the real ceiling is 2×. Fine for a
   staff-only surface.
10. **No Asterisk provider and no Android gateway app yet** — steps 19–20, as
    specified. The configuration surface, the device API and the provider seam
    are done and tested.

## 25. Production deployment

1. `git add -f backend/migrations/2026-08-29_add_calling.sql` (see §5), commit,
   `git push neworigin main` — CI deploys to the VM.
2. On boot, `main.py` calls `calling_store.ensure_schema()`; the four tables are
   created. **Already applied to the live database during verification, so this
   is a no-op there.** Optional manual run:
   `mysql -u <user> -p <db> < backend/migrations/2026-08-29_add_calling.sql`
3. In `backend/.env`, confirm `MKT_SECRET_KEY` is set (it is, if marketing
   connections work). Add `CALLING_GATEWAY_TOKEN=<random>` only when the Android
   gateway arrives.
4. Access: super admins and managers get **Calling** automatically. For anyone
   else, add `calling` to their Clerk `fol_access`.
5. Nothing to do for storage — verified on the VM: the service runs as
   **`mtmdash`**, which owns `/var/www/FastOrderLogic/backend`, so
   `backend/storage/calls/` is created on the first recording. Keep it out of any
   public `Alias`; recordings must never be served directly.
6. *Optional, for instant updates instead of 2 s polling* — on the host vhost and
   the VM vhost:
   ```apache
   ProxyPass        /api/calling/ws  ws://127.0.0.1:8000/calling/ws
   ProxyPassReverse /api/calling/ws  ws://127.0.0.1:8000/calling/ws
   ```
   then `sudo systemctl reload apache2` on both. Skipping this is safe.
7. Verify: open **Calling**, confirm the `TEST MODE` badge, run one test call.

**Rollback**: remove the two `include_router` lines and the startup block from
`main.py` and redeploy. The tables can stay — nothing else reads them.


---

## 26. Indian languages

Reused, not reimplemented. `services/language.py` — the same module the WhatsApp
bot uses, covering all 22 scheduled languages — detects the caller's language from
what they say, and `ai_service.build_prompt_layers(language)` supplies the reply
directive **you edit in Brain Map → Core Rules → Reply language**. One rule, both
channels.

Three voice-specific pieces:

| Piece | Behaviour |
|---|---|
| `agent.VOICE_LOCALES` | Maps each language `language.py` can *resolve to* onto a browser speech locale (`mr` → `mr-IN`). Keyed on the resolved set so it cannot drift; a test asserts every resolvable code has one |
| `agent.resolve_language()` | Sticky per call. On a phone people answer “ok” — script-less, detects as English. Taking that at face value would throw a Marathi caller back into English mid-sentence, so English only wins when nothing else has been heard yet. A genuine switch to another language still wins |
| `voice.js` `setLang()` | Retunes recognition *and* speech to the returned locale after every turn, and picks a synthesis voice that actually speaks the language — without that the engine reads Devanagari with English phonemes |

`language.py`'s `REPLY_IN` redirects carry through to the voice: a Konkani caller
is spoken to in Marathi, Kashmiri in Urdu, Santali in Hindi — exactly as on chat.

**The one ceiling.** Speech recognition must be given a single language *before*
anyone speaks, so the first utterance is heard in the opening locale
(Calling → Agents, default `en-IN`) and the switch happens from the caller's first
sentence onward. Set the opening locale to your commonest language. This is the
voice form of the romanised-Latin ceiling `language.py` already documents: a
Hindi sentence heard as `en-IN` comes back romanised, and romanised text is
undetectable by script.

**Verified live** with a real LLM call: `"मुझे फिंगरप्रिंट स्कैनर चाहिए, कीमत क्या है?"` →
detected `hi`, locale `hi-IN`, answered in Devanagari; `"ok"` afterwards stayed
Hindi; `"मला फिंगरप्रिंट स्कॅनर हवा आहे"` was correctly separated from Hindi as `mr`.

## 27. The two ring tones

They are deliberately different sounds, because they mean different things.

| Situation | Sound |
|---|---|
| Ordinary incoming call | The standard Indian double-ring — two low sine tones, repeating every 3 s |
| **AI → human handover** | A **rising three-note motif** (A4 → C♯5 → E5) on a triangle wave, repeating every 1.5 s — twice as often and unmistakably brighter |
| Takeover completes | A short two-note rising chime, so the staff member who won the race hears it even if they were not watching the screen |

The panel says it as well as sounds it: a banner reads **“AI → HUMAN HANDOVER —
the AI has been on this call. Answering joins a conversation already in
progress.”** The distinction is driven by whether the call was ever `AI_ACTIVE`,
remembered client-side because by ring time the status has already moved on.

## 28. On a phone

The staff interface is usable on a phone, and the recordings play on one.

- Scrollable tabs; the call panel's two columns stack; every control row wraps and
  the buttons go full-width; the call-detail record opens full-screen; tables and
  the tool log scroll inside their own containers.
- `sessionStorage` access is wrapped — Safari private mode throws rather than
  returning null, which would otherwise break device registration.
- The ringtone resumes its `AudioContext` on start, because iOS suspends every
  context until a user gesture.
- **Recordings play on iOS.** Chrome's MediaRecorder only produces WebM/Opus,
  which iOS Safari cannot play at all — a recording made at a desk would have been
  silent on the phone a manager actually carries. The server converts every WebM
  upload to AAC in an MP4 container (`audio/mp4`), which plays everywhere; Safari's
  own MP4 recordings pass through untouched. `preload="metadata"` so a phone on
  mobile data does not download the file until someone presses play.

## 29. What a call costs

Speech-to-text and text-to-speech are the **browser's**, so they cost nothing. The
only billed component is the LLM, on the OpenRouter wallet the chat bot already
uses.

Measured, not estimated — one real turn on `openai/gpt-4o-mini`:

| | |
|---|---|
| Prompt tokens per call | **6,839** (core rules + link allowlist + catalogue + caller context + 11 tool schemas) |
| Completion tokens | ~19–120 |
| Cost per LLM call | **$0.00104** at the configured $0.15/M in, $0.60/M out |
| A turn with no tool | 1 call → **$0.0010** |
| A turn that calls a tool | 2 calls + the tool result → **$0.0022** |

At 4–6 turns a minute with half of them using a tool:

> **≈ $0.007 – $0.010 per minute ≈ ₹0.60 – ₹0.90 per minute**, plus about
> $0.0003 once per call for the closing summary.

For comparison, a true speech-to-speech OpenAI Realtime session bills audio
tokens and lands one to two orders of magnitude higher; check current pricing
before assuming a figure. The cheapest saving here is not a model change — it is
the 6,839-token prompt, which is nearly identical on every turn and is a direct
candidate for prompt caching.
