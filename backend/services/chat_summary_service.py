"""
services/chat_summary_service.py
─────────────────────────────────
AI-generated daily chat summary — one OpenRouter call/day, fed a compact SQL
digest (never raw transcripts) to keep cost near-zero while still producing a
specific, useful analysis: how chats started, orders placed & paid (any
channel), COD requests (against policy — this store is prepaid-only),
conversion-improvement suggestions, sessions worth a human look, and a 0-100
health score. Written to `daily_chat_summaries`, one row per calendar date.

Called by services/chat_summary_scheduler.py (daily 8 PM + startup catch-up)
and read by GET /dashboard/chat-summary/latest.
"""

import json
import logging
import os
from datetime import date, datetime, timedelta
from typing import Optional

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal
from services.ai_service import (
    _OPENROUTER_KEY as OPENROUTER_KEY,
    _OPENROUTER_MODEL as OPENROUTER_MODEL,
    _OPENROUTER_URL as OPENROUTER_URL,
    reasoning_off,
    _COST_IN_PER_M as COST_IN_PER_M,
    _COST_OUT_PER_M as COST_OUT_PER_M,
)

logger = logging.getLogger(__name__)

# Same "approved" definition dashboard.py uses for the KPI cards — kept as a
# local copy (not imported from routes.dashboard) to avoid a routes->services
# import cycle, since routes/dashboard.py imports this module.
_APPROVED = (
    "LOWER(o.payment_status) IN ('paid','success','accepted') AND o.invoice_number IS NOT NULL "
    "AND o.invoice_number<>'' AND UPPER(o.invoice_number)<>'NA' AND INSTR(LOWER(o.invoice_number),'replace')=0"
)
_CHANNEL_CASE = (
    "CASE WHEN LOWER(o.channel)='ai_assistant' THEN 'AI Assistant' "
    "WHEN LOWER(o.channel)='offline' THEN 'Offline' WHEN LOWER(o.channel)='wix' THEN 'Wix' "
    "WHEN LOWER(o.channel) IN ('mtm-store','online','website') THEN 'mTm Store' ELSE 'Other' END"
)
_NM_SESS = "RIGHT(REGEXP_REPLACE(phone_number COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10)"
_NM_ORD = "RIGHT(REGEXP_REPLACE(COALESCE(c.mobile,oc.mobile,'') COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10)"

# Bounds on what gets sent to the LLM — the whole point of the digest approach
# is that cost stays flat regardless of how busy a day gets.
_MAX_NOTABLE = 18
_EXCERPT_CHARS = 140
_MAX_TOKENS = 900
# Middle ground for resolution detection: only the already-capped notable set
# gets its closing messages sent (never all sessions, never full transcripts)
# so the LLM can tell "closed naturally" from "cut off mid-need".
_TAIL_MESSAGES = 3
_TAIL_EXCERPT_CHARS = 110

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS daily_chat_summaries (
  id                 INT AUTO_INCREMENT PRIMARY KEY,
  summary_date       DATE NOT NULL,
  score              TINYINT UNSIGNED NULL,
  score_reason       VARCHAR(255) NULL,
  narrative          TEXT NULL,
  recommendations    JSON NULL,
  notable_sessions   JSON NULL,
  stats              JSON NULL,
  model              VARCHAR(60) NULL,
  prompt_tokens      INT UNSIGNED NULL,
  completion_tokens  INT UNSIGNED NULL,
  ai_cost            DECIMAL(10,6) NULL,
  generated_at       DATETIME NULL,
  status             VARCHAR(12) NOT NULL DEFAULT 'ok',
  error              TEXT NULL,
  created_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_daily_chat_summaries_date (summary_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


def _ensure_table(db: Session) -> None:
    db.execute(text(_CREATE_SQL))
    db.commit()


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day)
    return start, start + timedelta(days=1)


# ── Digest (pure SQL — no AI, no tokens) ────────────────────────────────────

def _build_digest(db: Session, d: date) -> tuple[dict, dict]:
    """Returns (digest, phone_by_session). `digest` is what gets JSON-serialized
    and sent to the LLM — it deliberately carries session_id, never a phone
    number. `phone_by_session` is looked up separately and only ever used
    locally, after the LLM responds, to attach a phone number to the sessions
    the LLM flagged — so the model reasons over session IDs only, but staff
    still see who to actually follow up with."""
    start, end = _day_bounds(d)
    p = {"start": start, "end": end}

    sessions = db.execute(text(
        f"SELECT id, phone_number, wa_contact_name, is_human, flag, {_NM_SESS} mob "
        "FROM chat_sessions WHERE created_at >= :start AND created_at < :end"
    ), p).mappings().all()

    digest = {
        "date": d.isoformat(), "total_sessions": len(sessions),
        "started_by": {"customer": 0, "template": 0},
        "orders_placed_paid": 0, "orders_placed_paid_by_channel": {},
        "cod_requests": 0, "escalated": 0, "ai_failures": 0,
        "awaiting_reply": 0, "human_handled": 0,
        # Resolved = order dispatched: chat has both the AWB/tracking-link message
        # and the dispatch-slip PDF — that's the terminal step, our work is done.
        # needs_attention = everything still open (order placed but not yet
        # dispatched, escalation, AI failure) — the "pick up tomorrow" list.
        "resolved": 0, "needs_attention": 0, "notable_sessions": [],
    }
    if not sessions:
        return digest, {}

    sess_ids = [int(s["id"]) for s in sessions]
    id_list = ",".join(str(i) for i in sess_ids)
    by_id = {int(s["id"]): dict(s) for s in sessions}

    # First message per session → started_by. A session can only open with an
    # 'ai'/'system' row if we reached out first (e.g. the shop_now template).
    first_rows = db.execute(text(
        "SELECT session_id, sender FROM ("
        "  SELECT m.session_id, m.sender, "
        "    ROW_NUMBER() OVER (PARTITION BY m.session_id ORDER BY m.timestamp ASC, m.id ASC) rn "
        f"  FROM chat_messages m WHERE m.session_id IN ({id_list})"
        ") x WHERE rn = 1"
    )).mappings().all()
    started_by = {}
    for r in first_rows:
        sb = "customer" if r["sender"] == "user" else "template"
        started_by[int(r["session_id"])] = sb
        digest["started_by"][sb] += 1

    # Last message per session → who's waiting on whom right now.
    last_rows = db.execute(text(
        "SELECT session_id, sender FROM ("
        "  SELECT m.session_id, m.sender, "
        "    ROW_NUMBER() OVER (PARTITION BY m.session_id ORDER BY m.timestamp DESC, m.id DESC) rn "
        f"  FROM chat_messages m WHERE m.session_id IN ({id_list})"
        ") x WHERE rn = 1"
    )).mappings().all()
    last_sender = {int(r["session_id"]): r["sender"] for r in last_rows}

    # Per-session aggregates: volume + policy/quality flags, all derived from
    # meta/message-text markers the app already writes on every AI reply.
    agg_rows = db.execute(text(
        "SELECT session_id, COUNT(*) msg_count, SUM(sender='user') user_msgs, "
        "SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(meta,'$.raw_intent'))='cod_inquiry' THEN 1 ELSE 0 END) cod_hits, "
        "SUM(CASE WHEN meta LIKE '%service_escalation%' OR meta LIKE '%cancel_escalation%' THEN 1 ELSE 0 END) esc_hits, "
        "SUM(CASE WHEN meta LIKE '%ai_failure%' THEN 1 ELSE 0 END) fail_hits, "
        "SUM(CASE WHEN message LIKE '%[ai_order_json]%' THEN 1 ELSE 0 END) order_hits, "
        # Successful dispatch steps (failed variants have distinct flow names, so
        # they don't count here). Both present ⇒ order shipped ⇒ chat resolved.
        "SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(meta,'$.flow'))='dispatch_tracking' THEN 1 ELSE 0 END) track_hits, "
        "SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(meta,'$.flow'))='dispatch_slip' THEN 1 ELSE 0 END) slip_hits, "
        "MIN(CASE WHEN sender='user' THEN message END) first_customer_msg "
        f"FROM chat_messages WHERE session_id IN ({id_list}) GROUP BY session_id"
    )).mappings().all()

    notable_candidates = []
    for r in agg_rows:
        sid = int(r["session_id"])
        sess = by_id.get(sid, {})
        cod = int(r["cod_hits"] or 0) > 0
        esc = int(r["esc_hits"] or 0) > 0
        fail = int(r["fail_hits"] or 0) > 0
        ordered = int(r["order_hits"] or 0) > 0
        resolved = int(r["track_hits"] or 0) > 0 and int(r["slip_hits"] or 0) > 0
        human = bool(sess.get("is_human")) or sess.get("flag") == "flagged"
        waiting = last_sender.get(sid) in ("ai", "system")

        if cod:
            digest["cod_requests"] += 1
        if esc:
            digest["escalated"] += 1
        if fail:
            digest["ai_failures"] += 1
        if waiting:
            digest["awaiting_reply"] += 1
        if human:
            digest["human_handled"] += 1
        if resolved:
            digest["resolved"] += 1

        # A dispatched chat is done — never surface it as pending, whatever else
        # it tripped. Everything else with a signal is "needs attention" and
        # becomes a candidate for the pick-up-tomorrow list.
        if resolved:
            continue
        order_open = ordered  # order placed but NOT dispatched → must be shipped
        flags = [f for f, hit in (
            ("order_placed_not_dispatched", order_open), ("cod_requested", cod),
            ("escalated", esc), ("ai_failure", fail), ("human_handled", human),
            ("awaiting_reply", waiting),
        ) if hit]
        if flags:
            digest["needs_attention"] += 1
            # An undispatched order is the costliest thing to leave hanging
            # (money committed, nothing shipped) → top priority; then policy/
            # quality issues; then human-handled; then stalled leads.
            severity = (
                3 if order_open
                else 2 if (cod or esc or fail)
                else 1 if human else 0
            )
            excerpt = (r["first_customer_msg"] or "")[:_EXCERPT_CHARS]
            notable_candidates.append({
                "severity": severity, "session_id": sid,
                "contact": sess.get("wa_contact_name") or None,
                "started_by": started_by.get(sid, "customer"),
                "flags": flags, "messages": int(r["msg_count"] or 0),
                "excerpt": excerpt,
            })

    notable_candidates.sort(key=lambda x: (-x["severity"], -x["messages"]))
    digest["notable_sessions"] = [
        {k: v for k, v in c.items() if k != "severity"}
        for c in notable_candidates[:_MAX_NOTABLE]
    ]

    # Resolution signal: last few messages of ONLY the capped notable sessions
    # (never the full day), so the LLM can judge "closed naturally" vs "cut
    # off mid-need" instead of guessing from just the opening line.
    notable_ids = [c["session_id"] for c in digest["notable_sessions"]]
    if notable_ids:
        nid_list = ",".join(str(i) for i in notable_ids)
        tail_rows = db.execute(text(
            "SELECT session_id, sender, message FROM ("
            "  SELECT m.session_id, m.sender, m.message, "
            "    ROW_NUMBER() OVER (PARTITION BY m.session_id ORDER BY m.timestamp DESC, m.id DESC) rn "
            f"  FROM chat_messages m WHERE m.session_id IN ({nid_list})"
            f") x WHERE rn <= {_TAIL_MESSAGES}"
        )).mappings().all()
        tails: dict = {}
        for r in tail_rows:
            tails.setdefault(int(r["session_id"]), []).append({
                "sender": r["sender"], "text": (r["message"] or "")[:_TAIL_EXCERPT_CHARS],
            })
        for c in digest["notable_sessions"]:
            # Rows come back newest-first per session — reverse so the tail
            # reads chronologically (oldest first, most recent message last).
            c["tail"] = list(reversed(tails.get(c["session_id"], [])))

    phone_by_session = {
        c["session_id"]: by_id.get(c["session_id"], {}).get("phone_number")
        for c in digest["notable_sessions"]
    }

    # Orders placed & paid — ANY channel (AI Assistant, Wix, mTm Store, Offline),
    # matched to today's chat customers by phone. Wix/mTm-store orders route
    # through payment_link / payment_qr / payment_pending_template /
    # order_confirmation_template chat flows, so a same-day chat is a real
    # signal even when the order itself wasn't placed inside the chat. created
    # OR updated today catches both "order placed today" and "older order paid
    # off today after a payment-reminder chat".
    day_mobs = {s["mob"] for s in sessions if s["mob"]}
    if day_mobs:
        order_rows = db.execute(text(
            f"SELECT o.order_id, {_CHANNEL_CASE} ch, {_NM_ORD} mob FROM orders o "
            "LEFT JOIN customer c ON c.customer_id=o.customer_id "
            "LEFT JOIN offline_customer oc ON oc.customer_id=o.offline_customer_id "
            f"WHERE {_APPROVED} AND ((o.created_at >= :start AND o.created_at < :end) "
            "OR (o.updated_at >= :start AND o.updated_at < :end))"
        ), p).mappings().all()
        matched = [r for r in order_rows if r["mob"] and r["mob"] in day_mobs]
        digest["orders_placed_paid"] = len({r["mob"] for r in matched})
        by_ch: dict = {}
        for r in matched:
            by_ch[r["ch"]] = by_ch.get(r["ch"], 0) + 1
        digest["orders_placed_paid_by_channel"] = by_ch

    return digest, phone_by_session


# ── LLM call (the only step that costs tokens) ──────────────────────────────

_SYSTEM_PROMPT = """You are the daily chat-operations analyst for mTm, a prepaid-only \
online store — Cash on Delivery is strictly against policy and must NEVER be \
suggested as a fix. You write an end-of-day SCORECARD + WORK SUMMARY: staff \
read it next morning to pick up whatever was left pending. You're given a \
compact digest of one day's WhatsApp customer chats (counts + a shortlist of \
notable sessions, not full transcripts). Be specific — reference the actual \
numbers, don't restate generic customer-service platitudes.

Key definitions in the digest:
- "resolved" = order DISPATCHED (the chat has both the AWB/tracking-link \
message and the dispatch-slip). That is the finish line — our work on that \
chat is done, do NOT flag resolved chats as pending.
- "needs_attention" = chats still open. The notable_sessions list is exactly \
this pick-up-tomorrow queue. A flag of "order_placed_not_dispatched" is the \
most urgent: money is committed but nothing shipped — it must be dispatched.
- Each notable session has "excerpt" (customer's opening line) and "tail" \
(its last few messages, oldest first). Use "tail" to judge whether it closed \
naturally or was left hanging, and to write a concrete next action.

For every notable session, "reason" must be a specific, actionable next step \
for the staff — e.g. "order placed, not yet dispatched — generate AWB and \
send dispatch slip" or "asked about installation charges, never answered — \
reply with pricing" — not a bare restatement of its flags.

Score rubric (0-100): reward resolution (resolved ÷ chats that had an order), \
penalise undispatched orders heavily, then weigh COD-request pressure (never \
fix by allowing COD), escalation/AI-failure rate, and stalled/unanswered \
chats. 90+ = excellent (little left open), 50-70 = average, below 40 = real \
problems / lots left pending.

Return ONLY a JSON object, no markdown fences, matching exactly:
{
  "score": <int 0-100>,
  "score_reason": "<one sentence tying the score to the specific numbers>",
  "narrative": "<1-2 plain-prose paragraphs: how the day went + what is left to do>",
  "recommendations": ["<specific, policy-compliant suggestion to improve chat-to-order conversion>", ...],
  "notable_sessions": [{"session_id": <int, must be one from the digest>, "reason": "<short, specific NEXT ACTION for staff>"}]
}
Give 3-6 recommendations and list only sessions genuinely needing follow-up \
(cap at 10), most urgent first — quality over quantity."""


def _call_llm(digest: dict) -> tuple[dict, dict]:
    """Returns (parsed_json, usage={prompt_tokens,completion_tokens,ai_cost})."""
    if not OPENROUTER_KEY:
        raise ValueError("OPENROUTER_API_KEY not set")

    payload = {
        "model": OPENROUTER_MODEL,
        **reasoning_off(OPENROUTER_MODEL),
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(digest, ensure_ascii=False)},
        ],
        "max_tokens": _MAX_TOKENS,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {OPENROUTER_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://mtm-store.com",
        "X-Title": "DaSh Daily Chat Summary",
    }
    resp = httpx.post(OPENROUTER_URL, json=payload, headers=headers, timeout=45)
    resp.raise_for_status()
    data = resp.json()

    usage = data.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    cost = round(pt / 1e6 * COST_IN_PER_M + ct / 1e6 * COST_OUT_PER_M, 6)

    choices = data.get("choices") or []
    raw = ((choices[0] or {}).get("message") or {}).get("content") if choices else None
    if not raw:
        raise RuntimeError("OpenRouter returned an empty response body")
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[4:] if raw.lower().startswith("json") else raw
    parsed = json.loads(raw)
    return parsed, {"prompt_tokens": pt, "completion_tokens": ct, "ai_cost": cost}


# ── Orchestration ────────────────────────────────────────────────────────────

def generate_daily_summary(target_date: Optional[date] = None) -> dict:
    """Builds the digest, calls the LLM, and upserts one row for the date.
    Safe to call more than once for the same date (overwrites)."""
    d = target_date or date.today()
    db = SessionLocal()
    try:
        _ensure_table(db)
        digest, phone_by_session = _build_digest(db, d)

        if digest["total_sessions"] == 0:
            _upsert(db, d, {
                "score": None, "score_reason": "No chat sessions that day.",
                "narrative": "No WhatsApp chats were recorded for this date.",
                "recommendations": [], "notable_sessions": [], "stats": digest,
                "model": None, "prompt_tokens": 0, "completion_tokens": 0,
                "ai_cost": 0, "status": "ok", "error": None,
            })
            logger.info("chat_summary: %s had 0 sessions, skipped LLM call", d)
            return digest

        try:
            parsed, usage = _call_llm(digest)
            notable_ids = {n["session_id"] for n in digest["notable_sessions"]}
            safe_notable = [
                {**n, "phone": phone_by_session.get(n["session_id"])}
                for n in (parsed.get("notable_sessions") or [])
                if isinstance(n, dict) and n.get("session_id") in notable_ids
            ][:10]
            _upsert(db, d, {
                "score": parsed.get("score"), "score_reason": parsed.get("score_reason"),
                "narrative": parsed.get("narrative"),
                "recommendations": parsed.get("recommendations") or [],
                "notable_sessions": safe_notable, "stats": digest,
                "model": OPENROUTER_MODEL, **usage, "status": "ok", "error": None,
            })
            logger.info(
                "chat_summary: generated for %s (score=%s, sessions=%s, cost=$%.6f)",
                d, parsed.get("score"), digest["total_sessions"], usage["ai_cost"],
            )
        except Exception as exc:
            logger.exception("chat_summary: LLM step failed for %s: %s", d, exc)
            _upsert(db, d, {
                "score": None, "score_reason": None, "narrative": None,
                "recommendations": [], "notable_sessions": [], "stats": digest,
                "model": OPENROUTER_MODEL, "prompt_tokens": 0, "completion_tokens": 0,
                "ai_cost": 0, "status": "failed", "error": str(exc)[:2000],
            })
        return digest
    finally:
        db.close()


def _upsert(db: Session, d: date, row: dict) -> None:
    db.execute(text(
        "INSERT INTO daily_chat_summaries "
        "(summary_date, score, score_reason, narrative, recommendations, notable_sessions, "
        " stats, model, prompt_tokens, completion_tokens, ai_cost, generated_at, status, error) "
        "VALUES (:summary_date, :score, :score_reason, :narrative, :recommendations, :notable_sessions, "
        " :stats, :model, :prompt_tokens, :completion_tokens, :ai_cost, NOW(), :status, :error) "
        "ON DUPLICATE KEY UPDATE score=VALUES(score), score_reason=VALUES(score_reason), "
        " narrative=VALUES(narrative), recommendations=VALUES(recommendations), "
        " notable_sessions=VALUES(notable_sessions), stats=VALUES(stats), model=VALUES(model), "
        " prompt_tokens=VALUES(prompt_tokens), completion_tokens=VALUES(completion_tokens), "
        " ai_cost=VALUES(ai_cost), generated_at=NOW(), status=VALUES(status), error=VALUES(error)"
    ), {
        "summary_date": d,
        "score": row["score"], "score_reason": row["score_reason"], "narrative": row["narrative"],
        "recommendations": json.dumps(row["recommendations"], ensure_ascii=False),
        "notable_sessions": json.dumps(row["notable_sessions"], ensure_ascii=False),
        "stats": json.dumps(row["stats"], ensure_ascii=False),
        "model": row["model"], "prompt_tokens": row["prompt_tokens"],
        "completion_tokens": row["completion_tokens"], "ai_cost": row["ai_cost"],
        "status": row["status"], "error": row["error"],
    })
    db.commit()


def summary_exists(db: Session, d: date) -> bool:
    _ensure_table(db)
    return db.execute(
        text("SELECT 1 FROM daily_chat_summaries WHERE summary_date = :d LIMIT 1"), {"d": d}
    ).first() is not None


def get_latest_summary() -> Optional[dict]:
    db = SessionLocal()
    try:
        _ensure_table(db)
        row = db.execute(text(
            "SELECT summary_date, score, score_reason, narrative, recommendations, "
            "notable_sessions, stats, generated_at, status "
            "FROM daily_chat_summaries ORDER BY summary_date DESC LIMIT 1"
        )).mappings().first()
        if not row:
            return None
        out = dict(row)
        out["summary_date"] = out["summary_date"].isoformat()
        out["generated_at"] = out["generated_at"].isoformat() if out["generated_at"] else None
        for k in ("recommendations", "notable_sessions", "stats"):
            v = out.get(k)
            out[k] = json.loads(v) if isinstance(v, str) else (v or ([] if k != "stats" else {}))
        return out
    finally:
        db.close()
