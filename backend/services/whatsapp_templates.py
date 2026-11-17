"""
services/whatsapp_templates.py
──────────────────────────────
WhatsApp message templates as a thing staff manage from the dashboard: list the
WABA's templates, create one (Meta reviews it), and send an approved one — to a
single number from the chat sidebar, or to a customer list built from a SQL
query the admin types, now or at a scheduled time.

Meta's shapes, pinned here because the API rejects anything else:

  create  POST /{WABA}/message_templates
          {name, language, category, components:[HEADER|BODY|FOOTER|BUTTONS]}
          A media HEADER needs a sample "handle" from the resumable-upload API
          (POST /{APP_ID}/uploads → POST /{upload_id} with the bytes).
          AUTHENTICATION templates carry no free text at all — Meta writes the
          wording; the spec only sets the knobs (expiry, security line, button).
  send    services/whatsapp_service.send_template_message, with components
          built from the template's own definition + the values for this send.

The WABA id lives on the "WhatsApp Marketing" row of Marketing → Connections
(mkt_connections.kind = 'whatsapp', account_ref), the same place
routes/marketing.py already reads it from. The token is WHATSAPP_ACCESS_TOKEN.

Cross-worker note: gunicorn runs two workers and the scheduler loop runs in
both. A batch is claimed with a single conditional UPDATE (status='scheduled'
→ 'running'), so exactly one worker ever sends it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal, engine

logger = logging.getLogger(__name__)

_WA_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
_WA_VERSION = os.getenv("WHATSAPP_API_VERSION", "v20.0")
_GRAPH = f"https://graph.facebook.com/{_WA_VERSION}"
_APP_ID = os.getenv("FACEBOOK_APP_ID", "")
_HEADERS = {"Authorization": f"Bearer {_WA_TOKEN}"}

# Meta's ceiling for a video header sample (and for a sent video).
MAX_VIDEO_BYTES = 16 * 1024 * 1024
# A double-clicked Send must not become two messages on one phone.
RESEND_COOLDOWN_SECONDS = 90
# Pause between recipients in a batch — Meta paces marketing sends per number,
# and a burst is what trips the 131049 cap.
BATCH_PAUSE_SECONDS = 0.2
# A batch whose claim is older than this was orphaned by a worker restart.
STALE_CLAIM = timedelta(hours=2)
SCHEDULER_INTERVAL_SECONDS = 60

VAR_RE = re.compile(r"\{\{(\d+)\}\}")
NAME_RE = re.compile(r"^[a-z0-9_]{1,512}$")
# Meta rejects a template parameter containing newlines, tabs, or 4+ spaces.
PARAM_NOISE_RE = re.compile(r"[\r\n\t]+|\s{4,}")


class TemplateError(ValueError):
    """A spec or value the API would refuse — reported to the staffer as-is."""


# ─── WABA + Graph ─────────────────────────────────────────────────────────────

def waba_id() -> str:
    from services.marketing import config, connections, store

    rows = store.list_connections(config.CONN_WHATSAPP, status=connections.STATUS_CONNECTED)
    ref = str((rows[0].get("account_ref") if rows else "") or "").strip()
    if not ref:
        raise TemplateError(
            "Add the WhatsApp Marketing connection (WhatsApp Business Account ID) "
            "in Marketing → Connections first."
        )
    return ref


def _graph_error(resp: httpx.Response, context: str) -> None:
    try:
        err = (resp.json() or {}).get("error") or {}
    except ValueError:
        err = {}
    if resp.status_code >= 400 or err:
        msg = err.get("error_user_msg") or err.get("message") or resp.text[:300]
        code = err.get("code")
        raise TemplateError(f"{context}: {msg}{f' (code {code})' if code else ''}")


async def list_templates(approved_only: bool = False) -> List[Dict[str, Any]]:
    waba = waba_id()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{_GRAPH}/{waba}/message_templates",
            params={
                "limit": 100,
                "fields": "id,name,status,category,language,components,rejected_reason",
            },
            headers=_HEADERS,
        )
    _graph_error(resp, "WhatsApp templates")
    rows = resp.json().get("data") or []
    if approved_only:
        rows = [t for t in rows if str(t.get("status") or "").upper() == "APPROVED"]
    return rows


async def get_template(name: str) -> Optional[Dict[str, Any]]:
    return next((t for t in await list_templates() if t.get("name") == name), None)


async def upload_sample_handle(media_url: str, kind: str) -> str:
    """Resumable upload of the header sample → Meta's `h` handle.

    The upload session is opened on the APP (not the WABA), which is why
    FACEBOOK_APP_ID is needed here and nowhere else in the WhatsApp code.
    """
    if not _APP_ID:
        raise TemplateError("FACEBOOK_APP_ID is not set on the server, so a media header sample cannot be uploaded.")
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
        media = await client.get(media_url)
        if media.status_code != 200 or not media.content:
            raise TemplateError(f"Could not download the sample from {media_url}")
        data = media.content
        if kind == "video" and len(data) > MAX_VIDEO_BYTES:
            raise TemplateError("The sample video is over 16 MB, which WhatsApp will not accept as a header.")
        file_type = "video/mp4" if kind == "video" else (
            media.headers.get("content-type", "").split(";")[0] or "image/jpeg"
        )
        opened = await client.post(
            f"{_GRAPH}/{_APP_ID}/uploads",
            params={
                "file_name": media_url.rsplit("/", 1)[-1][:100] or "sample",
                "file_length": len(data),
                "file_type": file_type,
            },
            headers=_HEADERS,
        )
        _graph_error(opened, "Opening the sample upload")
        upload_id = opened.json().get("id")
        done = await client.post(
            f"{_GRAPH}/{upload_id}",
            content=data,
            headers={"Authorization": f"OAuth {_WA_TOKEN}", "file_offset": "0"},
        )
        _graph_error(done, "Uploading the sample")
        handle = done.json().get("h")
    if not handle:
        raise TemplateError("Meta returned no handle for the sample upload.")
    return str(handle)


# ─── Create ───────────────────────────────────────────────────────────────────

def _var_count(s: str) -> int:
    nums = [int(n) for n in VAR_RE.findall(s or "")]
    if nums and (min(nums) != 1 or max(nums) != len(set(nums))):
        raise TemplateError("Variables must be numbered {{1}}, {{2}}, … without gaps.")
    return len(set(nums))


def build_create_components(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Meta's `components` for a create call, from the dashboard's spec.

    Pure: the media sample handle is resolved by the caller (needs the network)
    and arrives on spec["header"]["handle"].
    """
    if not NAME_RE.match(str(spec.get("name") or "")):
        raise TemplateError("Template name must be lowercase letters, digits and underscores only.")
    category = str(spec.get("category") or "MARKETING").upper()
    if category not in ("MARKETING", "UTILITY", "AUTHENTICATION"):
        raise TemplateError("Category must be MARKETING, UTILITY or AUTHENTICATION.")

    if category == "AUTHENTICATION":
        otp = spec.get("otp") or {}
        expiry = int(otp.get("expiry_minutes") or 10)
        if not 1 <= expiry <= 90:
            raise TemplateError("Code expiry must be between 1 and 90 minutes.")
        return [
            {"type": "BODY", "add_security_recommendation": bool(otp.get("security_recommendation", True))},
            {"type": "FOOTER", "code_expiration_minutes": expiry},
            {"type": "BUTTONS", "buttons": [
                {"type": "OTP", "otp_type": "COPY_CODE", "text": str(otp.get("button_text") or "Copy code")[:25]},
            ]},
        ]

    comps: List[Dict[str, Any]] = []
    header = spec.get("header") or {}
    fmt = str(header.get("format") or "none").lower()
    if fmt == "text":
        htext = str(header.get("text") or "").strip()
        if not htext or len(htext) > 60:
            raise TemplateError("A text header needs 1–60 characters.")
        comp: Dict[str, Any] = {"type": "HEADER", "format": "TEXT", "text": htext}
        if _var_count(htext) == 1:
            comp["example"] = {"header_text": ["Sample"]}
        elif _var_count(htext) > 1:
            raise TemplateError("A text header can hold one variable at most.")
        comps.append(comp)
    elif fmt in ("image", "video", "document"):
        if not header.get("handle"):
            raise TemplateError(f"A {fmt} header needs a sample {fmt}.")
        comps.append({"type": "HEADER", "format": fmt.upper(),
                      "example": {"header_handle": [str(header["handle"])]}})
    elif fmt != "none":
        raise TemplateError("Header must be none, text, image, video or document.")

    body = str(spec.get("body") or "").strip()
    if not body or len(body) > 1024:
        raise TemplateError("Body text is required and must be under 1024 characters.")
    n = _var_count(body)
    body_comp: Dict[str, Any] = {"type": "BODY", "text": body}
    if n:
        samples = [str(x) for x in (spec.get("body_samples") or [])]
        body_comp["example"] = {"body_text": [[samples[i] if i < len(samples) and samples[i] else f"Sample {i + 1}" for i in range(n)]]}
    comps.append(body_comp)

    footer = str(spec.get("footer") or "").strip()
    if footer:
        if len(footer) > 60:
            raise TemplateError("Footer must be under 60 characters.")
        comps.append({"type": "FOOTER", "text": footer})

    buttons = spec.get("buttons") or []
    if len(buttons) > 3:
        raise TemplateError("At most 3 buttons.")
    out_buttons = []
    for b in buttons:
        label = str(b.get("text") or "").strip()[:25]
        if not label:
            raise TemplateError("Every button needs a label.")
        btype = str(b.get("type") or "url").lower()
        if btype == "quick_reply":
            out_buttons.append({"type": "QUICK_REPLY", "text": label})
            continue
        if btype == "phone_number":
            phone = str(b.get("phone_number") or "").strip()
            if not re.fullmatch(r"\+\d{10,15}", phone):
                raise TemplateError(f"Button '{label}' needs a phone number like +919311886444.")
            out_buttons.append({"type": "PHONE_NUMBER", "text": label, "phone_number": phone})
            continue
        url = str(b.get("url") or "").strip()
        if not url.startswith("https://"):
            raise TemplateError(f"Button '{label}' needs an https:// URL.")
        vars_in_url = VAR_RE.findall(url)
        if vars_in_url and (vars_in_url != ["1"] or not url.endswith("{{1}}")):
            raise TemplateError(f"Button '{label}': only {{{{1}}}} is allowed, and only at the end of the URL.")
        btn: Dict[str, Any] = {"type": "URL", "text": label, "url": url}
        if vars_in_url:
            btn["example"] = [url.replace("{{1}}", "sample")]
        out_buttons.append(btn)
    if out_buttons:
        comps.append({"type": "BUTTONS", "buttons": out_buttons})
    return comps


async def create_template(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Create on the WABA. Meta puts it straight into review."""
    header = dict(spec.get("header") or {})
    fmt = str(header.get("format") or "none").lower()
    if fmt in ("image", "video", "document") and not header.get("handle"):
        sample = str(header.get("sample_url") or "").strip()
        if not sample:
            raise TemplateError(f"A {fmt} header needs a sample {fmt} URL.")
        header["handle"] = await upload_sample_handle(sample, fmt)
    components = build_create_components({**spec, "header": header})

    payload = {
        "name": spec["name"],
        "language": str(spec.get("language") or "en"),
        "category": str(spec.get("category") or "MARKETING").upper(),
        "components": components,
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{_GRAPH}/{waba_id()}/message_templates", json=payload, headers=_HEADERS
        )
    _graph_error(resp, "Creating the template")
    body = resp.json()
    logger.info("WA template created name=%s id=%s status=%s", spec["name"], body.get("id"), body.get("status"))
    return {"id": body.get("id"), "status": body.get("status"), "category": body.get("category")}


# ─── Send ─────────────────────────────────────────────────────────────────────

def _clean_param(value: Any) -> str:
    return PARAM_NOISE_RE.sub(" ", str(value if value is not None else "")).strip()


class _Row(dict):
    """`"{name}".format_map(row)` with a blank for a column the query lacks."""

    def __missing__(self, key):
        return ""


def fill_values(values: Dict[str, Any], row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Substitute `{column}` placeholders in every value from one audience row."""
    if not row:
        return values
    src = _Row({str(k): ("" if v is None else v) for k, v in row.items()})

    def sub(v):
        if isinstance(v, str):
            try:
                return v.format_map(src)
            except (ValueError, IndexError, KeyError):
                return v
        if isinstance(v, list):
            return [sub(x) for x in v]
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        return v

    return sub(values)


def build_send_components(template: Dict[str, Any], values: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Send-time components from Meta's template definition + this send's values.

    values = {header_media_url?, header_text?, body:[…], buttons:{"0": suffix}, code?}
    """
    values = values or {}
    comps: List[Dict[str, Any]] = []
    category = str(template.get("category") or "").upper()

    if category == "AUTHENTICATION":
        code = _clean_param(values.get("code"))
        if not code:
            raise TemplateError("An authentication template needs the one-time code.")
        return [
            {"type": "body", "parameters": [{"type": "text", "text": code}]},
            {"type": "button", "sub_type": "url", "index": "0",
             "parameters": [{"type": "text", "text": code}]},
        ]

    for comp in template.get("components") or []:
        ctype = str(comp.get("type") or "").upper()
        if ctype == "HEADER":
            fmt = str(comp.get("format") or "TEXT").upper()
            if fmt in ("IMAGE", "VIDEO", "DOCUMENT"):
                link = str(values.get("header_media_url") or "").strip()
                if not link.startswith("http"):
                    raise TemplateError(f"This template needs a {fmt.lower()} for its header.")
                key = fmt.lower()
                media: Dict[str, Any] = {"link": link}
                if key == "document":
                    media["filename"] = str(values.get("header_filename") or "document.pdf")
                comps.append({"type": "header", "parameters": [{"type": key, key: media}]})
            elif fmt == "TEXT" and VAR_RE.search(comp.get("text") or ""):
                htext = _clean_param(values.get("header_text"))
                if not htext:
                    raise TemplateError("This template's header has a variable that needs a value.")
                comps.append({"type": "header", "parameters": [{"type": "text", "text": htext}]})
        elif ctype == "BODY":
            n = len(set(VAR_RE.findall(comp.get("text") or "")))
            if n:
                body_vals = [_clean_param(v) for v in (values.get("body") or [])]
                if len(body_vals) < n or any(not v for v in body_vals[:n]):
                    raise TemplateError(f"This template's body needs {n} value(s).")
                comps.append({"type": "body", "parameters": [
                    {"type": "text", "text": v} for v in body_vals[:n]
                ]})
        elif ctype == "BUTTONS":
            suffixes = values.get("buttons") or {}
            for idx, btn in enumerate(comp.get("buttons") or []):
                if str(btn.get("type") or "").upper() == "URL" and VAR_RE.search(btn.get("url") or ""):
                    suffix = _clean_param(suffixes.get(str(idx)) or suffixes.get(idx))
                    if not suffix:
                        raise TemplateError(f"Button '{btn.get('text')}' needs its link value.")
                    comps.append({"type": "button", "sub_type": "url", "index": str(idx),
                                  "parameters": [{"type": "text", "text": suffix}]})
    return comps


def render_text(template: Dict[str, Any], values: Dict[str, Any]) -> str:
    """What the customer actually reads: body with its values, footer, button labels."""
    body_vals = [_clean_param(v) for v in (values or {}).get("body") or []]
    parts: List[str] = []
    for comp in template.get("components") or []:
        ctype = str(comp.get("type") or "").upper()
        if ctype == "HEADER" and str(comp.get("format") or "").upper() == "TEXT":
            parts.append(VAR_RE.sub(lambda m: _clean_param((values or {}).get("header_text")), comp.get("text") or ""))
        elif ctype == "BODY":
            parts.append(VAR_RE.sub(
                lambda m: body_vals[int(m.group(1)) - 1] if int(m.group(1)) <= len(body_vals) else m.group(0),
                comp.get("text") or "",
            ))
        elif ctype == "FOOTER" and comp.get("text"):
            parts.append(comp["text"])
        elif ctype == "BUTTONS":
            labels = [f"[{b.get('text')}]" for b in comp.get("buttons") or [] if b.get("text")]
            if labels:
                parts.append("  ".join(labels))
    return "\n\n".join(p for p in parts if p)


def _first_button_link(template: Dict[str, Any], values: Dict[str, Any]) -> tuple[str, str]:
    """The first URL button, resolved, for the chat bubble's link card."""
    for comp in template.get("components") or []:
        if str(comp.get("type") or "").upper() != "BUTTONS":
            continue
        for idx, btn in enumerate(comp.get("buttons") or []):
            if str(btn.get("type") or "").upper() == "URL":
                url = str(btn.get("url") or "")
                suffix = str((values.get("buttons") or {}).get(str(idx)) or "")
                return url.replace("{{1}}", suffix), str(btn.get("text") or "")
    return "", ""


def _recent_template(db: Session, session_id: int, name: str) -> bool:
    """Was this template already sent to this chat moments ago?"""
    row = db.execute(
        text(
            "SELECT id FROM chat_messages WHERE session_id = :sid "
            "AND message LIKE :pat AND timestamp >= :since LIMIT 1"
        ),
        {
            "sid": session_id,
            "pat": f"[template:{name}]%",
            "since": datetime.now() - timedelta(seconds=RESEND_COOLDOWN_SECONDS),
        },
    ).first()
    return row is not None


async def send_to_number(
    db: Session,
    phone: str,
    template: Dict[str, Any],
    values: Dict[str, Any],
    contact_name: str = "",
    row: Optional[Dict[str, Any]] = None,
    meta_extra: Optional[Dict[str, Any]] = None,
    lead_source: str = "admin",
) -> Dict[str, Any]:
    """The one per-recipient path: chat session, dedupe, send, log into the chat.

    `phone` must already be normalised (12 digits). Raises TemplateError for a
    bad value, and whatever whatsapp_service raises when Meta refuses.
    """
    from services.chat_service import ensure_chat_session_columns, get_or_create_session, save_message
    from services.whatsapp_service import send_template_message

    name = str(template.get("name") or "")
    values = fill_values(values or {}, row)
    components = build_send_components(template, values)

    ensure_chat_session_columns(db)
    session = get_or_create_session(db, phone, (contact_name or "").strip())
    if _recent_template(db, session["id"], name):
        raise TemplateError("This template was already sent to this number moments ago.")

    wa_resp = await send_template_message(
        to=phone,
        template_name=name,
        language=str((template.get("language") or "en")),
        components=components,
    )
    if (wa_resp or {}).get("status") == "skipped":
        raise TemplateError(f"WhatsApp send skipped: {(wa_resp or {}).get('reason', 'not configured')}")

    # Same rule as the shop_now send: tag the origin, but never overwrite an
    # affiliate/IndiaMART source — commission is attributed off that column.
    db.execute(
        text(
            "UPDATE chat_sessions SET lead_source = :src, updated_at = :now "
            "WHERE id = :sid AND (lead_source IS NULL OR lead_source = '')"
        ),
        {"src": lead_source, "now": datetime.now(), "sid": session["id"]},
    )
    db.commit()

    wa_id = None
    try:
        wa_id = (wa_resp or {}).get("messages", [{}])[0].get("id")
    except (IndexError, AttributeError, TypeError):
        pass

    link, label = _first_button_link(template, values)
    media = str(values.get("header_media_url") or "")
    header_fmt = next(
        (str(c.get("format") or "").lower() for c in template.get("components") or []
         if str(c.get("type") or "").upper() == "HEADER"), "",
    )
    meta: Dict[str, Any] = {
        "flow": "operator_template",
        "template_name": name,
        "wa_send_status": "sent",
    }
    if media and header_fmt in ("image", "video", "document"):
        meta.update({
            "media_type": header_fmt,
            "mime_type": {"video": "video/mp4", "document": "application/pdf"}.get(header_fmt, "image/*"),
            "media_url": media,
            "download_url": str(values.get("header_download_url") or media),
        })
        if header_fmt == "document":
            meta["file_name"] = str(values.get("header_filename") or "document.pdf")
    if link:
        meta.update({"product_link": link, "product_name": label or name})
    meta.update(meta_extra or {})
    message_id = save_message(
        db, session["id"], "system",
        f"[template:{name}] {render_text(template, values) or name}",
        wa_message_id=wa_id, meta=meta,
    )
    return {"session_id": session["id"], "message_id": message_id, "wa_message_id": wa_id}


# ─── Audience from SQL ────────────────────────────────────────────────────────

def check_sql(sql: str) -> str:
    """The textual guard. The real one is the READ ONLY transaction it runs in."""
    s = (sql or "").strip()
    if s.endswith(";"):
        s = s[:-1].rstrip()
    if not s:
        raise TemplateError("Enter a SELECT query.")
    if ";" in s:
        raise TemplateError("One statement only.")
    if not re.match(r"^(select|with)\b", s, re.IGNORECASE):
        raise TemplateError("Only a SELECT (or WITH … SELECT) query is allowed.")
    return s


def pick_phones(columns: List[str], rows: List[tuple], cap: int) -> Dict[str, Any]:
    """Phone column → normalised, de-duplicated, capped; each phone keeps its row."""
    from services.chat_service import normalize_phone

    lowered = [c.lower() for c in columns]
    idx = next((i for i, c in enumerate(lowered) if "phone" in c or "mobile" in c), 0)
    seen, recipients, invalid = set(), [], 0
    for r in rows:
        phone = normalize_phone(str(r[idx] if r[idx] is not None else ""))
        if len(phone) != 12:
            invalid += 1
            continue
        if phone in seen:
            continue
        seen.add(phone)
        recipients.append({"phone": phone, "row": dict(zip(columns, r))})
    capped = len(recipients) > cap
    return {
        "phone_column": columns[idx] if columns else "",
        "total_rows": len(rows),
        "invalid": invalid,
        "capped": capped,
        "recipients": recipients[:cap],
    }


def audience_from_sql(sql: str, cap: int) -> Dict[str, Any]:
    """Run the admin's query read-only, bounded, and turn it into recipients."""
    s = check_sql(sql)
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("START TRANSACTION READ ONLY")
        try:
            # Statement-level hint, not SET SESSION: the connection goes back to
            # the pool afterwards and must not carry a 5 s cap into the app.
            cur.execute(f"SELECT /*+ MAX_EXECUTION_TIME(5000) */ * FROM ({s}) audience LIMIT {int(cap) + 1}")
            columns = [d[0] for d in cur.description or []]
            rows = [tuple(r) for r in cur.fetchall()]
        finally:
            cur.execute("ROLLBACK")
            cur.close()
    except TemplateError:
        raise
    except Exception as exc:  # pymysql surfaces the MySQL message — show it
        raise TemplateError(f"Query failed: {str(exc)[:300]}") from exc
    finally:
        raw.close()
    out = pick_phones(columns, rows, cap)
    out["columns"] = columns
    out["sample_rows"] = [dict(zip(columns, r)) for r in rows[:10]]
    return out


def audience_cap() -> int:
    from services.marketing.channels import whatsapp_marketing
    return whatsapp_marketing.MAX_AUDIENCE


# ─── Batch jobs ───────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wa_template_sends (
    id            VARCHAR(36)  NOT NULL,
    template_name VARCHAR(512) NOT NULL,
    sql_text      TEXT         NOT NULL,
    values_json   LONGTEXT     NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'scheduled',
    scheduled_for DATETIME     NOT NULL,
    claimed_by    VARCHAR(64)  NULL,
    claimed_at    DATETIME     NULL,
    total         INT          NOT NULL DEFAULT 0,
    sent          INT          NOT NULL DEFAULT 0,
    failed        INT          NOT NULL DEFAULT 0,
    failures_json LONGTEXT     NULL,
    error         TEXT         NULL,
    created_by    VARCHAR(64)  NULL,
    created_at    DATETIME     NOT NULL,
    updated_at    DATETIME     NOT NULL,
    PRIMARY KEY (id),
    KEY idx_wa_sends_due (status, scheduled_for)
)
"""
_SCHEMA_READY = False


def ensure_schema(db: Session) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    db.execute(text(_SCHEMA))
    db.commit()
    _SCHEMA_READY = True


def _now() -> datetime:
    from services.marketing.store import now
    return now()


def create_job(
    db: Session, *, template_name: str, sql: str, values: Dict[str, Any],
    scheduled_for: datetime, total: int, created_by: str = "",
) -> str:
    import uuid

    ensure_schema(db)
    job_id = str(uuid.uuid4())
    now = _now()
    db.execute(
        text(
            "INSERT INTO wa_template_sends (id, template_name, sql_text, values_json, status, "
            "scheduled_for, total, created_by, created_at, updated_at) VALUES "
            "(:id, :name, :sql, :vals, 'scheduled', :when, :total, :by, :now, :now)"
        ),
        {"id": job_id, "name": template_name, "sql": sql, "vals": json.dumps(values or {}),
         "when": scheduled_for, "total": total, "by": created_by[:64], "now": now},
    )
    db.commit()
    return job_id


def claim_job(db: Session, job_id: str) -> bool:
    """Exactly one worker wins: the UPDATE is conditional on the status."""
    ensure_schema(db)
    worker = f"{socket.gethostname()}:{os.getpid()}"[:64]
    res = db.execute(
        text(
            "UPDATE wa_template_sends SET status = 'running', claimed_by = :w, claimed_at = :now, "
            "updated_at = :now WHERE id = :id AND status = 'scheduled'"
        ),
        {"w": worker, "now": _now(), "id": job_id},
    )
    db.commit()
    return res.rowcount == 1


def cancel_job(db: Session, job_id: str) -> bool:
    ensure_schema(db)
    res = db.execute(
        text(
            "UPDATE wa_template_sends SET status = 'cancelled', updated_at = :now "
            "WHERE id = :id AND status = 'scheduled'"
        ),
        {"now": _now(), "id": job_id},
    )
    db.commit()
    return res.rowcount == 1


def _row_to_job(row) -> Dict[str, Any]:
    d = dict(row._mapping)
    d["values"] = json.loads(d.pop("values_json") or "{}")
    d["failures"] = json.loads(d.pop("failures_json") or "[]")
    return d


def list_jobs(db: Session, limit: int = 20) -> List[Dict[str, Any]]:
    ensure_schema(db)
    rows = db.execute(
        text("SELECT * FROM wa_template_sends ORDER BY created_at DESC LIMIT :lim"),
        {"lim": limit},
    ).fetchall()
    return [_row_to_job(r) for r in rows]


def _due_job_ids(db: Session) -> List[str]:
    ensure_schema(db)
    now = _now()
    rows = db.execute(
        text(
            "SELECT id FROM wa_template_sends WHERE "
            "(status = 'scheduled' AND scheduled_for <= :now) "
            "OR (status = 'running' AND claimed_at < :stale) "
            "ORDER BY scheduled_for LIMIT 5"
        ),
        {"now": now, "stale": now - STALE_CLAIM},
    ).fetchall()
    return [str(r[0]) for r in rows]


async def run_batch(job_id: str) -> None:
    """Send one claimed job. Progress is written after every row so the other
    worker can serve it, and one bad number never aborts the rest."""
    from services.whatsapp_service import extract_error_detail

    db = SessionLocal()
    try:
        job = db.execute(
            text("SELECT * FROM wa_template_sends WHERE id = :id"), {"id": job_id}
        ).first()
        if not job:
            return
        job = _row_to_job(job)

        def finish(status: str, error: str = "", **counts):
            sets = ", ".join(f"{k} = :{k}" for k in counts)
            db.execute(
                text(
                    f"UPDATE wa_template_sends SET status = :st, error = :err, updated_at = :now"
                    f"{', ' + sets if sets else ''} WHERE id = :id"
                ),
                {"st": status, "err": error[:2000] or None, "now": _now(), "id": job_id, **counts},
            )
            db.commit()

        try:
            template = await get_template(job["template_name"])
            if not template or str(template.get("status") or "").upper() != "APPROVED":
                finish("failed", f"Template '{job['template_name']}' is not approved any more.")
                return
            audience = audience_from_sql(job["sql_text"], audience_cap())
        except TemplateError as exc:
            finish("failed", str(exc))
            return

        recipients = audience["recipients"]
        sent, failures = 0, []
        db.execute(
            text("UPDATE wa_template_sends SET total = :t, updated_at = :now WHERE id = :id"),
            {"t": len(recipients), "now": _now(), "id": job_id},
        )
        db.commit()
        for r in recipients:
            try:
                await send_to_number(db, r["phone"], template, job["values"], row=r["row"])
                sent += 1
            except Exception as exc:  # noqa: BLE001 — record and continue
                failures.append({"phone": r["phone"], "error": extract_error_detail(exc)[:200]})
            db.execute(
                text(
                    "UPDATE wa_template_sends SET sent = :s, failed = :f, failures_json = :fj, "
                    "updated_at = :now WHERE id = :id"
                ),
                {"s": sent, "f": len(failures), "fj": json.dumps(failures[:50]),
                 "now": _now(), "id": job_id},
            )
            db.commit()
            await asyncio.sleep(BATCH_PAUSE_SECONDS)
        finish("done" if sent or not recipients else "failed",
               "" if sent or not recipients else "Every send failed.",
               sent=sent, failed=len(failures))
        logger.info("WA template batch %s: %s sent, %s failed (%s)",
                    job_id, sent, len(failures), job["template_name"])
    except Exception:
        logger.exception("WA template batch %s crashed", job_id)
        try:
            db.execute(
                text("UPDATE wa_template_sends SET status = 'failed', error = 'crashed — see server log', updated_at = :now WHERE id = :id"),
                {"now": _now(), "id": job_id},
            )
            db.commit()
        except Exception:
            pass
    finally:
        db.close()


async def _scheduler_loop() -> None:
    while True:
        try:
            db = SessionLocal()
            try:
                due = _due_job_ids(db)
                claimed = []
                for job_id in due:
                    # A stale 'running' row has to be re-armed before it can be claimed.
                    db.execute(
                        text("UPDATE wa_template_sends SET status = 'scheduled' WHERE id = :id "
                             "AND status = 'running' AND claimed_at < :stale"),
                        {"id": job_id, "stale": _now() - STALE_CLAIM},
                    )
                    db.commit()
                    if claim_job(db, job_id):
                        claimed.append(job_id)
            finally:
                db.close()
            for job_id in claimed:
                await run_batch(job_id)
        except Exception:
            logger.exception("WA template scheduler tick failed")
        await asyncio.sleep(SCHEDULER_INTERVAL_SECONDS)


_SCHEDULER_TASK: Optional[asyncio.Task] = None


def start_wa_send_scheduler() -> Optional[asyncio.Task]:
    global _SCHEDULER_TASK
    if _SCHEDULER_TASK and not _SCHEDULER_TASK.done():
        return _SCHEDULER_TASK
    _SCHEDULER_TASK = asyncio.create_task(_scheduler_loop())
    logger.info("WA template send scheduler started interval=%ss", SCHEDULER_INTERVAL_SECONDS)
    return _SCHEDULER_TASK
