"""
services/mail_inbox.py
──────────────────────
The super-admin Inbox's mail half: one Google Workspace mailbox (sales@) read
over IMAP and sent over SMTP with an app password. Gmail stays the store for
mail itself, so folders, labels, drafts and spam always match Gmail.

Gmail's IMAP extensions do the Gmail-like parts:
  X-GM-LABELS  labels on a message (label/unlabel, Important = \\Important)
  X-GM-THRID   conversation id (conversation view, thread in the reader)
  X-GM-MSGID   stable message id across folders (undo, snooze)
  X-GM-RAW     Gmail search syntax (search box, inbox category tabs, filters)
  MOVE/UIDPLUS move between folders, drafts
  QUOTA        storage used

What IMAP cannot do (snooze, scheduled/undo send, filters, blocked senders,
mute, vacation responder) lives in services/mail_store.py + mail_automation.py.

.env (VM):
  MAIL_INBOX_USER          sales@mtm-store.com
  MAIL_INBOX_APP_PASSWORD  16-char Google app password (spaces are fine)
  MAIL_INBOX_FROM_NAME     optional display name for sent mail
  MAIL_INBOX_IMAP_HOST / MAIL_INBOX_SMTP_HOST  default imap/smtp.gmail.com
"""
from __future__ import annotations

import base64
import email
import email.policy
import imaplib
import io
import logging
import os
import quopri
import re
import smtplib
import ssl
import threading
import time
import zipfile
from collections import OrderedDict
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid, parsedate_to_datetime
from html import unescape
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PAGE_SIZE = 50
_THREAD_CAP = 60          # messages shown in one conversation
_INLINE_CAP = 3 * 1024 * 1024
_WINDOW_MIN = 1500        # newest messages scanned to build conversations

_SPECIAL = {
    "\\all": "all",
    "\\sent": "sent",
    "\\drafts": "drafts",
    "\\junk": "spam",
    "\\trash": "trash",
    "\\flagged": "starred",
    "\\important": "important",
}
_ORDER = ["inbox", "starred", "snoozed", "important", "sent", "scheduled", "drafts", "all", "spam", "trash"]
SNOOZE_LABEL = "Snoozed"   # Gmail's own Snoozed is not exposed over IMAP
CATEGORIES = ["primary", "promotions", "social", "updates", "forums"]


class MailNotConfigured(RuntimeError):
    pass


def _cfg() -> Dict[str, str]:
    user = (os.getenv("MAIL_INBOX_USER") or "").strip()
    pw = (os.getenv("MAIL_INBOX_APP_PASSWORD") or "").replace(" ", "").strip()
    return {
        "user": user,
        "password": pw,
        "from_name": (os.getenv("MAIL_INBOX_FROM_NAME") or "").strip(),
        "imap": os.getenv("MAIL_INBOX_IMAP_HOST") or "imap.gmail.com",
        "smtp": os.getenv("MAIL_INBOX_SMTP_HOST") or "smtp.gmail.com",
    }


def configured() -> bool:
    c = _cfg()
    return bool(c["user"] and c["password"])


def account() -> str:
    return _cfg()["user"]


# ── modified UTF-7 (RFC 3501 §5.1.3) — Gmail label names on the wire ─────────
def utf7_decode(name: str) -> str:
    def repl(m):
        chunk = m.group(1)
        if not chunk:
            return "&"
        b = chunk.replace(",", "/")
        b += "=" * (-len(b) % 4)
        return base64.b64decode(b).decode("utf-16-be")

    return re.sub(r"&([^-]*)-", repl, name)


def utf7_encode(name: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            raw = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _label_arg(label: str) -> str:
    """System labels (\\Inbox, \\Important) go as atoms, user labels quoted."""
    if label == "INBOX":
        return "\\Inbox"
    return label if label.startswith("\\") else _q(label)


def _uidset(uids) -> str:
    clean = [str(int(u)) for u in uids]
    if not clean:
        raise ValueError("no messages selected")
    return ",".join(clean)


# ── one connection per worker ────────────────────────────────────────────────
# ponytail: one lock per worker serialises IMAP calls. Two super admins and the
# automation loop are nowhere near contention; a small pool if that changes.
_lock = threading.RLock()
_conn: Optional[imaplib.IMAP4_SSL] = None
_folders_cache: Optional[List[dict]] = None


def _connect() -> imaplib.IMAP4_SSL:
    global _conn
    c = _cfg()
    if not (c["user"] and c["password"]):
        raise MailNotConfigured("Mail inbox is not configured")
    conn = imaplib.IMAP4_SSL(c["imap"], timeout=30)
    conn.login(c["user"], c["password"])
    _conn = conn
    return conn


def _drop():
    global _conn
    try:
        if _conn is not None:
            _conn.logout()
    except Exception:
        pass
    _conn = None


def _run(fn):
    """Run fn(conn) on the shared connection; reconnect once if it went stale."""
    with _lock:
        for attempt in (0, 1):
            try:
                conn = _conn or _connect()
                return fn(conn)
            except (imaplib.IMAP4.abort, OSError, ssl.SSLError) as exc:
                logger.info("IMAP reconnect (%s)", exc)
                _drop()
                if attempt:
                    raise
            except imaplib.IMAP4.error as exc:
                if "AUTHENTICATIONFAILED" in str(exc) or "Invalid credentials" in str(exc):
                    _drop()
                    raise MailNotConfigured("Gmail rejected the app password") from exc
                raise


def _check(typ, data, what="IMAP"):
    if typ != "OK":
        msg = data[0].decode(errors="replace") if data and isinstance(data[0], bytes) else str(data)
        raise RuntimeError(f"{what} failed: {msg}")
    return data


def _select(conn, folder: str, readonly: bool = False) -> Tuple[int, str]:
    typ, data = conn.select(_q(folder), readonly=readonly)
    _check(typ, data, "Opening folder")
    validity = (conn.response("UIDVALIDITY")[1] or [b"0"])[0]
    return int(data[0] or 0), (validity or b"0").decode()


# ── IMAP s-expressions (BODYSTRUCTURE) ───────────────────────────────────────
_TOK = re.compile(rb'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|(NIL)\b|([^\s()"]+))')


def parse_sexp(data: bytes):
    """Parse one parenthesised IMAP list into nested Python lists."""
    pos, stack, cur = 0, [], None
    while pos < len(data):
        m = _TOK.match(data, pos)
        if not m or m.end() == pos:
            break
        pos = m.end()
        op, cl, qs, nil, atom = m.groups()
        if op:
            new: list = []
            if cur is not None:
                cur.append(new)
                stack.append(cur)
            cur = new
        elif cl:
            if not stack:
                return cur
            cur = stack.pop()
        elif cur is None:
            continue
        elif qs is not None:
            cur.append(qs.replace(b'\\"', b'"').replace(b"\\\\", b"\\").decode("utf-8", "replace"))
        elif nil:
            cur.append(None)
        else:
            cur.append(atom.decode("utf-8", "replace"))
    return cur


def _balanced(data: bytes, start: int) -> bytes:
    """data[start] == '(' → the whole balanced list, quote-aware."""
    depth, i, inq = 0, start, False
    while i < len(data):
        ch = data[i:i + 1]
        if inq:
            if ch == b"\\":
                i += 1
            elif ch == b'"':
                inq = False
        elif ch == b'"':
            inq = True
        elif ch == b"(":
            depth += 1
        elif ch == b")":
            depth -= 1
            if depth == 0:
                return data[start:i + 1]
        i += 1
    return data[start:]


def _bodystructure(meta: bytes):
    i = meta.find(b"BODYSTRUCTURE (")
    if i < 0:
        return None
    return parse_sexp(_balanced(meta, i + len(b"BODYSTRUCTURE ")))


def _params(lst) -> Dict[str, str]:
    out = {}
    if isinstance(lst, list):
        for k, v in zip(lst[::2], lst[1::2]):
            if isinstance(k, str):
                out[k.lower()] = v or ""
    return out


def _hdecode(s: str) -> str:
    try:
        return str(make_header(decode_header(s or "")))
    except Exception:
        return s or ""


def walk_structure(bs, path: str = ""):
    """Yield (part_number, info) for every leaf part of a BODYSTRUCTURE."""
    if not isinstance(bs, list) or not bs:
        return
    if isinstance(bs[0], list):  # multipart: children then subtype
        n = 0
        for child in bs:
            if not isinstance(child, list):
                break
            n += 1
            yield from walk_structure(child, f"{path}.{n}" if path else str(n))
        return
    params = _params(bs[2] if len(bs) > 2 else None)
    disp, dparams = None, {}
    for el in bs[7:]:
        if isinstance(el, list) and el and isinstance(el[0], str) and el[0].lower() in ("attachment", "inline"):
            disp, dparams = el[0].lower(), _params(el[1] if len(el) > 1 else None)
            break
    name = dparams.get("filename") or params.get("name") or ""
    yield path or "1", {
        "type": f"{(bs[0] or '').lower()}/{(bs[1] or '').lower()}",
        "charset": params.get("charset") or "utf-8",
        "encoding": (bs[5] or "7bit").lower() if len(bs) > 5 and isinstance(bs[5], str) else "7bit",
        "size": int(bs[6]) if len(bs) > 6 and str(bs[6]).isdigit() else 0,
        "disposition": disp,
        "filename": _hdecode(name),
    }


def structure_summary(bs) -> dict:
    parts = list(walk_structure(bs))
    attachments = [p["filename"] for _, p in parts
                   if p["filename"] and (p["disposition"] == "attachment" or not p["type"].startswith("text/"))
                   and p["disposition"] != "inline"]
    snippet_part = next(((n, p) for n, p in parts if p["type"] == "text/plain" and p["disposition"] != "attachment"), None) \
        or next(((n, p) for n, p in parts if p["type"] == "text/html" and p["disposition"] != "attachment"), None)
    return {"attachments": attachments, "snippet_part": snippet_part}


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(style|script|head|title)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", html)
    html = re.sub(r"<[^>]+>", " ", html)
    return unescape(html)


def snippet_from(raw: bytes, part: dict) -> str:
    enc = part["encoding"]
    if enc == "base64":
        b = re.sub(rb"[^A-Za-z0-9+/=]", b"", raw)
        b = b[: len(b) - len(b) % 4]
        try:
            raw = base64.b64decode(b)
        except Exception:
            raw = b""
    elif enc == "quoted-printable":
        raw = quopri.decodestring(raw)
    try:
        text = raw.decode(part["charset"], "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    if part["type"] == "text/html":
        text = _html_to_text(text)
    text = re.sub(r"(?m)^>.*$", " ", text)  # quoted replies
    return re.sub(r"\s+", " ", text).strip()[:220]


_snippets: "OrderedDict[tuple, str]" = OrderedDict()


def _cache_snippet(key, val=None):
    if val is None:
        v = _snippets.get(key)
        if v is not None:
            _snippets.move_to_end(key)
        return v
    _snippets[key] = val
    if len(_snippets) > 8000:
        _snippets.popitem(last=False)
    return val


# ── folders / labels / quota ─────────────────────────────────────────────────
_LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')


def _parse_list_line(line: bytes) -> Optional[dict]:
    m = _LIST_RE.match(line)
    if not m:
        return None
    flags = m.group("flags").decode().lower().split()
    raw = m.group("name").decode()
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if "\\noselect" in flags:
        return None
    kind = "inbox" if raw.upper() == "INBOX" else next(
        (_SPECIAL[f] for f in flags if f in _SPECIAL), "label")
    name = "Inbox" if kind == "inbox" else utf7_decode(raw)
    if kind != "label" and name.startswith("[Gmail]/"):
        name = name[len("[Gmail]/"):]
    if kind == "all":
        name = "All Mail"
    if kind == "label" and name == SNOOZE_LABEL:
        kind = "snoozed"
    return {"id": raw, "name": name, "kind": kind}


def _folders(conn) -> List[dict]:
    global _folders_cache
    typ, data = conn.list()
    _check(typ, data, "Listing folders")
    out = [f for f in (_parse_list_line(x) for x in data if isinstance(x, bytes)) if f]
    out.sort(key=lambda f: (_ORDER.index(f["kind"]) if f["kind"] in _ORDER else 99, f["name"].lower()))
    _folders_cache = out
    return out


def _folder_of(conn, kind: str) -> Optional[str]:
    for f in _folders_cache or _folders(conn):
        if f["kind"] == kind:
            return f["id"]
    return None


def _kind_of(conn, folder: str) -> str:
    return next((f["kind"] for f in (_folders_cache or _folders(conn)) if f["id"] == folder), "label")


def list_folders() -> List[dict]:
    def work(conn):
        folders = _folders(conn)
        # Pipelined: send every STATUS, then read the replies. One round trip
        # (~0.3s to Gmail) instead of one per label, all under the shared lock.
        # ponytail: uses imaplib's private _command/_command_complete.
        tags = [conn._command("STATUS", _q(f["id"]), "(MESSAGES UNSEEN)") for f in folders]
        for t in tags:
            try:
                conn._command_complete("STATUS", t)
            except imaplib.IMAP4.error:
                pass
        _, lines = conn._untagged_response("OK", [None], "STATUS")
        counts = {}
        for line in lines or []:
            m = re.match(rb'"?(.*?)"? \(MESSAGES (\d+) UNSEEN (\d+)\)', line) if isinstance(line, bytes) else None
            if m:
                counts[m.group(1).replace(b'\\"', b'"').replace(b"\\\\", b"\\").decode()] = (int(m.group(2)), int(m.group(3)))
        for f in folders:
            f["total"], f["unread"] = counts.get(f["id"], (0, 0))
        return folders

    return _run(work)


def quota() -> Optional[dict]:
    def work(conn):
        try:
            typ, data = conn.getquotaroot("INBOX")
        except imaplib.IMAP4.error:
            return None
        flat = b" ".join(x for x in (data or []) if isinstance(x, bytes))
        for row in data or []:
            if isinstance(row, list):
                flat += b" " + b" ".join(x for x in row if isinstance(x, bytes))
        m = re.search(rb"STORAGE (\d+) (\d+)", flat)
        return {"used_kb": int(m.group(1)), "limit_kb": int(m.group(2))} if m else None

    return _run(work)


def _label_name_ok(name: str) -> str:
    name = (name or "").strip().strip("/")
    if not name or len(name) > 225:
        raise ValueError("Label name is required (max 225 characters)")
    if name.lower() in ("inbox", "[gmail]") or name.startswith("[Gmail]"):
        raise ValueError("That name is reserved")
    return name


def create_label(name: str) -> dict:
    name = _label_name_ok(name)

    def work(conn):
        _check(*conn.create(_q(utf7_encode(name))), "Creating label")
        _folders(conn)
        return {"id": utf7_encode(name), "name": name, "kind": "label"}

    return _run(work)


def rename_label(label_id: str, new_name: str) -> dict:
    new_name = _label_name_ok(new_name)

    def work(conn):
        if _kind_of(conn, label_id) not in ("label", "snoozed"):
            raise ValueError("System folders can't be renamed")
        _check(*conn.rename(_q(label_id), _q(utf7_encode(new_name))), "Renaming label")
        _folders(conn)
        return {"id": utf7_encode(new_name), "name": new_name, "kind": "label"}

    return _run(work)


def delete_label(label_id: str) -> dict:
    """Deleting a Gmail label keeps its messages (they stay in All Mail)."""
    def work(conn):
        if _kind_of(conn, label_id) not in ("label",):
            raise ValueError("System folders can't be deleted")
        _check(*conn.delete(_q(label_id)), "Deleting label")
        _folders(conn)
        return {"ok": True}

    return _run(work)


# ── fetch parsing ────────────────────────────────────────────────────────────
_BODY_LIT = re.compile(rb"BODY\[[^\]]*\](?:<\d+>)? \{\d+\}$")
_NEW_MSG = re.compile(rb"^\d+ \(")


def _parse_fetch(data) -> List[dict]:
    """imaplib FETCH output → [{meta: bytes, body: bytes}].

    A response can carry several literals (a BODYSTRUCTURE filename, then the
    BODY[...] we asked for); only the one right after BODY[...] is the body,
    the rest fold back into meta as quoted strings so the parsers still work."""
    out: List[dict] = []
    for item in data:
        if isinstance(item, tuple):
            head, lit = item[0], item[1] or b""
            if _NEW_MSG.match(head) or not out:
                out.append({"meta": b"", "body": b""})
            cur = out[-1]
            if _BODY_LIT.search(head.rstrip()):
                cur["meta"] += head
                cur["body"] = lit
            else:
                head = re.sub(rb"\{\d+\}\s*$", b"", head.rstrip())
                cur["meta"] += head + b' "' + lit.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        elif isinstance(item, bytes) and out and item.strip() != b")":
            out[-1]["meta"] += b" " + item
    return out


def _labels_from(meta: bytes) -> List[str]:
    i = meta.find(b"X-GM-LABELS (")
    if i < 0:
        return []
    lst = parse_sexp(_balanced(meta, i + len(b"X-GM-LABELS "))) or []
    return [str(x) for x in lst if x]


def _addr_list(value) -> List[dict]:
    if not value:
        return []
    return [{"name": n, "email": a} for n, a in getaddresses([str(value)]) if a or n]


def _hdr(msg, name) -> str:
    try:
        return str(msg.get(name) or "")
    except Exception:
        return ""


def _iso(datestr: str) -> Optional[str]:
    try:
        return parsedate_to_datetime(datestr).isoformat()
    except Exception:
        return None


def _num(meta: bytes, key: bytes) -> Optional[str]:
    m = re.search(key + rb" (\d+)", meta)
    return m.group(1).decode() if m else None


_FETCH_LIST = ("(UID FLAGS INTERNALDATE X-GM-LABELS X-GM-THRID X-GM-MSGID BODYSTRUCTURE "
               "BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE LIST-UNSUBSCRIBE)])")


def _summary(entry: dict) -> Optional[dict]:
    meta = entry["meta"]
    uid = _num(meta, rb"UID")
    if not uid:
        return None
    fm = re.search(rb"FLAGS \(([^)]*)\)", meta)
    flags = fm.group(1).decode().split() if fm else []
    idate = re.search(rb'INTERNALDATE "([^"]+)"', meta)
    hdr = email.message_from_bytes(entry["body"] or b"", policy=email.policy.default)
    frm = _addr_list(_hdr(hdr, "From"))
    date = _iso(_hdr(hdr, "Date"))
    if not date and idate:
        date = _iso(idate.group(1).decode())
    all_labels = _labels_from(meta)
    bs = _bodystructure(meta)
    st = structure_summary(bs) if bs else {"attachments": [], "snippet_part": None}
    return {
        "uid": int(uid),
        "msgid": _num(meta, rb"X-GM-MSGID"),
        "thread_id": _num(meta, rb"X-GM-THRID"),
        "from": frm[0] if frm else {"name": "", "email": ""},
        "to": _addr_list(_hdr(hdr, "To")) + _addr_list(_hdr(hdr, "Cc")),
        "subject": _hdr(hdr, "Subject") or "(no subject)",
        "date": date,
        "unread": "\\Seen" not in flags,
        "starred": "\\Flagged" in flags,
        "draft": "\\Draft" in flags,
        "important": "\\Important" in all_labels,
        "in_inbox": "\\Inbox" in all_labels,
        "has_attachments": bool(st["attachments"]),
        "attachments": st["attachments"][:5],
        "unsubscribe": bool(_hdr(hdr, "List-Unsubscribe")),
        "labels": [utf7_decode(l) for l in all_labels if not l.startswith("\\")],
        "_snippet_part": st["snippet_part"],
    }


def _fill_snippets(conn, folder: str, validity: str, rows: List[dict]) -> None:
    """One partial FETCH per distinct part number — usually one or two calls."""
    need: Dict[str, List[dict]] = {}
    for r in rows:
        key = (folder, validity, r["uid"])
        hit = _cache_snippet(key)
        if hit is not None:
            r["snippet"] = hit
        elif r.get("_snippet_part"):
            need.setdefault(r["_snippet_part"][0], []).append(r)
        else:
            r["snippet"] = ""
    for part, group in need.items():
        if not re.fullmatch(r"[\d.]+", part):
            continue
        try:
            typ, data = conn.uid("FETCH", _uidset([r["uid"] for r in group]), f"(UID BODY.PEEK[{part}]<0.2048>)")
        except imaplib.IMAP4.error:
            continue
        by_uid = {}
        for e in _parse_fetch(data if typ == "OK" else []):
            u = _num(e["meta"], rb"UID")
            if u:
                by_uid[int(u)] = e["body"]
        for r in group:
            r["snippet"] = _cache_snippet((folder, validity, r["uid"]),
                                          snippet_from(by_uid.get(r["uid"], b""), r["_snippet_part"][1]))


def _search(conn, query: str) -> List[int]:
    conn.literal = query.encode("utf-8")
    typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
    _check(typ, data, "Search")
    return sorted((int(x) for x in (data[0] or b"").split()), reverse=True)


def _thread_ids(conn, uids: List[int]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for i in range(0, len(uids), 800):
        typ, data = conn.uid("FETCH", _uidset(uids[i:i + 800]), "(UID X-GM-THRID)")
        for line in data if typ == "OK" else []:
            if isinstance(line, bytes):
                u, t = _num(line, rb"UID"), _num(line, rb"X-GM-THRID")
                if u:
                    out[int(u)] = t or u
    return out


def build_query(q: str = "", category: str = "") -> str:
    parts = [q.strip()] if q and q.strip() else []
    if category == "primary":  # X-GM-RAW category:primary matches nothing; Primary = not another tab
        parts.append(" ".join(f"-category:{c}" for c in CATEGORIES[1:]))
    elif category in CATEGORIES:
        parts.append(f"category:{category}")
    return " ".join(parts)


def list_conversations(folder: str, page: int = 0, q: str = "", category: str = "",
                       threaded: bool = True, page_size: int = PAGE_SIZE) -> dict:
    """Gmail's list: conversations (or single messages) newest first.

    Conversations are grouped by X-GM-THRID over the newest messages (a window
    that grows with the page number) rather than the whole folder, so All Mail
    with 100k messages costs the same as the inbox. When the window does not
    cover the folder the total is reported as approximate, like Gmail's
    "1–50 of many"."""
    page = max(0, int(page))
    page_size = max(10, min(100, int(page_size)))

    def work(conn):
        exists, validity = _select(conn, folder, readonly=True)
        query = build_query(q, category)
        if query:
            uids = _search(conn, query)
            window = uids[: max(_WINDOW_MIN, (page + 2) * page_size * 4)]
            complete = len(window) == len(uids)
        else:
            n = min(exists, max(_WINDOW_MIN, (page + 2) * page_size * 4))
            if not n:
                return {"total": 0, "approx": False, "page": page, "page_size": page_size, "items": []}
            typ, data = conn.fetch(f"{exists - n + 1}:{exists}", "(UID)")
            window = sorted((int(_num(x, rb"UID")) for x in data if isinstance(x, bytes) and _num(x, rb"UID")),
                            reverse=True)
            complete = n == exists
        if not window:
            return {"total": 0, "approx": False, "page": page, "page_size": page_size, "items": []}
        thr = _thread_ids(conn, window) if threaded else {u: str(u) for u in window}
        groups: "OrderedDict[str, List[int]]" = OrderedDict()
        for u in window:  # newest first → first sight orders the thread
            groups.setdefault(thr.get(u, str(u)), []).append(u)
        keys = list(groups)
        chunk = keys[page * page_size:(page + 1) * page_size]
        if not chunk:
            return {"total": len(keys), "approx": not complete, "page": page, "page_size": page_size, "items": []}
        fetch_uids = [u for k in chunk for u in groups[k][:12]]
        typ, data = conn.uid("FETCH", _uidset(fetch_uids), _FETCH_LIST)
        _check(typ, data, "Fetching messages")
        by_uid = {s["uid"]: s for s in (_summary(e) for e in _parse_fetch(data)) if s}
        latest = [by_uid[groups[k][0]] for k in chunk if groups[k][0] in by_uid]
        _fill_snippets(conn, folder, validity, latest)
        me = account().lower()
        items = []
        for k in chunk:
            members = [by_uid[u] for u in groups[k] if u in by_uid]
            if not members:
                continue
            last = members[0]
            people, seen = [], set()
            for m in reversed(members):  # oldest first, like Gmail's "A, B, me (3)"
                who = m["from"]
                key = (who.get("email") or "").lower()
                if key in seen:
                    continue
                seen.add(key)
                people.append({"name": "me" if key == me else (who.get("name") or who.get("email")),
                               "unread": m["unread"]})
            atts = []
            for m in members:
                atts.extend(a for a in m["attachments"] if a not in atts)
            labels = []
            for m in members:
                labels.extend(l for l in m["labels"] if l not in labels)
            items.append({
                "key": k, "thread_id": last["thread_id"], "uids": groups[k], "count": len(groups[k]),
                "uid": last["uid"], "msgid": last["msgid"], "from": last["from"], "to": last["to"],
                "participants": people[-4:], "subject": last["subject"], "snippet": last.get("snippet", ""),
                "date": last["date"], "unread": any(m["unread"] for m in members),
                "starred": any(m["starred"] for m in members),
                "important": any(m["important"] for m in members),
                "draft": any(m["draft"] for m in members),
                "in_inbox": any(m["in_inbox"] for m in members),
                "has_attachments": bool(atts), "attachments": atts[:3], "labels": labels,
                "msgids": [m["msgid"] for m in members if m["msgid"]],
            })
        contacts = [m["from"] for m in by_uid.values()] + [a for m in by_uid.values() for a in m["to"]]
        return {"total": len(keys), "approx": not complete, "page": page, "page_size": page_size,
                "items": items, "_contacts": contacts}

    return _run(work)


# ── one message / conversation ───────────────────────────────────────────────
def _attachments(msg) -> List[dict]:
    out = []
    for idx, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        disp = part.get_content_disposition()
        fname = part.get_filename()
        if disp == "attachment" or (fname and disp != "inline") or (fname and not part.get("Content-ID")):
            try:
                size = len(part.get_payload(decode=True) or b"")
            except Exception:
                size = 0
            out.append({"idx": idx, "filename": fname or f"attachment-{idx}",
                        "mime": part.get_content_type(), "size": size})
    return out


def _inline_cids(msg, html: str) -> str:
    if "cid:" not in html:
        return html
    budget = _INLINE_CAP
    for part in msg.walk():
        cid = (part.get("Content-ID") or "").strip("<> ")
        if not cid or part.get_content_maintype() != "image":
            continue
        data = part.get_payload(decode=True) or b""
        if len(data) > budget:
            continue
        budget -= len(data)
        html = html.replace(f"cid:{cid}", f"data:{part.get_content_type()};base64,{base64.b64encode(data).decode()}")
    return html


def _unsubscribe(value: str) -> dict:
    links = re.findall(r"<([^>]+)>", value or "")
    https = next((l for l in links if l.lower().startswith("https://")), "")
    mailto = next((l for l in links if l.lower().startswith("mailto:")), "")
    return {"url": https, "mailto": mailto} if (https or mailto) else {}


def parse_message(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    html, text = "", ""
    try:
        b = msg.get_body(preferencelist=("html",))
        html = b.get_content() if b else ""
    except Exception:
        html = ""
    try:
        b = msg.get_body(preferencelist=("plain",))
        text = b.get_content() if b else ""
    except Exception:
        text = ""
    if not html and not text and not msg.is_multipart():
        try:
            text = msg.get_content()
        except Exception:
            text = (msg.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if not text and html:
        text = re.sub(r"[ \t]+", " ", _html_to_text(html)).strip()
    return {
        "from": (_addr_list(_hdr(msg, "From")) or [{"name": "", "email": ""}])[0],
        "to": _addr_list(_hdr(msg, "To")),
        "cc": _addr_list(_hdr(msg, "Cc")),
        "bcc": _addr_list(_hdr(msg, "Bcc")),
        "reply_to": _addr_list(_hdr(msg, "Reply-To")),
        "subject": _hdr(msg, "Subject") or "(no subject)",
        "date": _iso(_hdr(msg, "Date")),
        "message_id": _hdr(msg, "Message-ID"),
        "references": _hdr(msg, "References"),
        "in_reply_to": _hdr(msg, "In-Reply-To"),
        "unsubscribe": _unsubscribe(_hdr(msg, "List-Unsubscribe")),
        "mailed_by": (_hdr(msg, "Return-Path").strip("<> ").split("@")[-1] or ""),
        "html": _inline_cids(msg, html) if html else "",
        "text": text,
        "attachments": _attachments(msg),
    }


def _fetch_full(conn, fld, uids):
    _select(conn, fld, readonly=True)
    typ, data = conn.uid("FETCH", _uidset(uids), "(UID FLAGS X-GM-LABELS X-GM-THRID X-GM-MSGID BODY.PEEK[])")
    _check(typ, data, "Fetching message")
    out = []
    for e in _parse_fetch(data):
        uid = _num(e["meta"], rb"UID")
        if not uid:
            continue
        m = parse_message(e["body"] or b"")
        fm = re.search(rb"FLAGS \(([^)]*)\)", e["meta"])
        flags = fm.group(1).decode().split() if fm else []
        labels = _labels_from(e["meta"])
        m.update({
            "uid": int(uid), "folder": fld,
            "msgid": _num(e["meta"], rb"X-GM-MSGID"), "thread_id": _num(e["meta"], rb"X-GM-THRID"),
            "unread": "\\Seen" not in flags, "starred": "\\Flagged" in flags, "draft": "\\Draft" in flags,
            "important": "\\Important" in labels, "in_inbox": "\\Inbox" in labels,
            "labels": [utf7_decode(l) for l in labels if not l.startswith("\\")],
        })
        out.append(m)
    return out


def get_message(folder: str, uid: int, mark_read: bool = True) -> dict:
    uid = int(uid)

    def work(conn):
        main = _fetch_full(conn, folder, [uid])
        if not main:
            raise LookupError("Message not found — it may have moved.")
        msg = main[0]
        thread = [msg]
        kind = _kind_of(conn, folder)
        all_mail = _folder_of(conn, "all")
        # Spam and Trash are outside All Mail, so their threads are single messages.
        if msg["thread_id"] and all_mail and kind not in ("spam", "trash"):
            _select(conn, all_mail, readonly=True)
            typ, data = conn.uid("SEARCH", "X-GM-THRID", msg["thread_id"])
            if typ == "OK":
                tuids = sorted(int(x) for x in (data[0] or b"").split())[-_THREAD_CAP:]
                if len(tuids) > 1:
                    thread = _fetch_full(conn, all_mail, tuids)
                    for t in thread:
                        if t["msgid"] == msg["msgid"]:
                            t.update({"uid": uid, "folder": folder})
                    thread.sort(key=lambda t: t["date"] or "")
        if mark_read:  # opening a conversation reads all of it, like Gmail
            unread = {}
            for t in thread:
                if t["unread"]:
                    unread.setdefault(t["folder"], []).append(t["uid"])
            for fld, us in unread.items():
                _select(conn, fld)
                conn.uid("STORE", _uidset(us), "+FLAGS", "(\\Seen)")
        msg["unread"] = False
        return {"message": msg, "thread": thread}

    return _run(work)


def raw_message(folder: str, uid: int) -> bytes:
    def work(conn):
        _select(conn, folder, readonly=True)
        typ, data = conn.uid("FETCH", str(int(uid)), "(BODY.PEEK[])")
        _check(typ, data, "Fetching message")
        entries = _parse_fetch(data)
        if not entries:
            raise LookupError("Message not found")
        return entries[0]["body"]

    return _run(work)


def get_attachment(folder: str, uid: int, idx: int) -> dict:
    msg = email.message_from_bytes(raw_message(folder, uid), policy=email.policy.default)
    parts = list(msg.walk())
    if not (0 <= int(idx) < len(parts)) or parts[int(idx)].is_multipart():
        raise LookupError("Attachment not found")
    part = parts[int(idx)]
    return {"data": part.get_payload(decode=True) or b"", "mime": part.get_content_type(),
            "filename": part.get_filename() or f"attachment-{idx}"}


def attachments_zip(folder: str, uid: int) -> dict:
    msg = email.message_from_bytes(raw_message(folder, uid), policy=email.policy.default)
    buf, used = io.BytesIO(), set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for a in _attachments(msg):
            part = list(msg.walk())[a["idx"]]
            name = os.path.basename(a["filename"]) or f"file-{a['idx']}"
            base, n = name, 1
            while name in used:
                n += 1
                name = f"{n}-{base}"
            used.add(name)
            z.writestr(name, part.get_payload(decode=True) or b"")
    subject = re.sub(r"[^\w\- ]+", "", _hdr(msg, "Subject"))[:60].strip() or "attachments"
    return {"data": buf.getvalue(), "mime": "application/zip", "filename": f"{subject}.zip"}


def forward_attachments(folder: str, uid: int, keep: Optional[List[int]] = None) -> List[dict]:
    msg = email.message_from_bytes(raw_message(folder, uid), policy=email.policy.default)
    parts = list(msg.walk())
    out = []
    for a in _attachments(msg):
        if keep is not None and a["idx"] not in keep:
            continue
        out.append({"data": parts[a["idx"]].get_payload(decode=True) or b"",
                    "mime": a["mime"], "filename": a["filename"]})
    return out


# ── actions ──────────────────────────────────────────────────────────────────
ACTIONS = {"move", "label", "unlabel", "star", "unstar", "read", "unread", "important", "unimportant",
           "spam", "notspam", "trash", "restore", "archive", "delete_forever"}
_INVERSE = {"star": "unstar", "unstar": "star", "read": "unread", "unread": "read",
            "important": "unimportant", "unimportant": "important", "label": "unlabel", "unlabel": "label"}


def _uids_for_msgids(conn, msgids: List[str]) -> List[int]:
    found = []
    for mid in msgids:
        if not str(mid).isdigit():
            continue
        typ, data = conn.uid("SEARCH", "X-GM-MSGID", str(mid))
        if typ == "OK":
            found.extend(int(x) for x in (data[0] or b"").split())
    return found


def _msgids_for(conn, uids: List[int]) -> List[str]:
    typ, data = conn.uid("FETCH", _uidset(uids), "(UID X-GM-MSGID)")
    return [m for m in (_num(x, rb"X-GM-MSGID") for x in (data if typ == "OK" else []) if isinstance(x, bytes)) if m]


def act(folder: str, uids: Optional[List[int]], action: str, target: str = "",
        msgids: Optional[List[str]] = None, select_all: Optional[dict] = None) -> dict:
    """Apply one action. Returns {"ok", "count", "undo": [ops]} where each undo op
    is itself an act() call by message id (uids change when Gmail moves mail)."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown action {action}")

    def work(conn):
        if _folders_cache is None:
            _folders(conn)
        ids = {f["id"] for f in _folders_cache}
        if folder not in ids:
            raise ValueError("Unknown folder")
        kind = _kind_of(conn, folder)
        _select(conn, folder)
        if select_all is not None:
            query = build_query(select_all.get("q", ""), select_all.get("category", ""))
            u = _search(conn, query) if query else _search(conn, "in:anywhere") if kind == "all" else \
                [int(x) for x in (_check(*conn.uid("SEARCH", "ALL"), "Search")[0] or b"").split()]
        elif msgids:
            u = _uids_for_msgids(conn, msgids)
        else:
            u = [int(x) for x in uids or []]
        if not u:
            return {"ok": True, "count": 0, "undo": []}
        uset = _uidset(u)
        all_mail = _folder_of(conn, "all")
        trash, spam = _folder_of(conn, "trash"), _folder_of(conn, "spam")
        want_undo = len(u) <= 500 and action != "delete_forever"
        mids = _msgids_for(conn, u) if want_undo else []
        here = folder if kind in ("inbox", "label", "snoozed") else None
        undo: List[dict] = []

        def move(dest):
            if not dest or dest == folder:
                return
            dkind = _kind_of(conn, dest)
            if kind == "all" and dkind in ("inbox", "label", "snoozed"):
                # Never MOVE out of All Mail: Gmail turns that expunge into Trash.
                _check(*conn.uid("STORE", uset, "+X-GM-LABELS", f"({_label_arg(dest)})"), "Labelling")
                return
            _check(*conn.uid("MOVE", uset, _q(dest)), "Moving")

        def put_back_from(src):
            """Undo op restoring mids that now live in `src` to this folder."""
            if src in (trash, spam):
                return {"folder": src, "msgids": mids, "action": "move", "target": here or all_mail}
            if here:
                return {"folder": all_mail, "msgids": mids, "action": "label", "target": here}
            return None

        if action == "move":
            if target not in ids:
                raise ValueError("Unknown destination folder")
            move(target)
            if mids and here and _kind_of(conn, target) in ("label", "inbox", "snoozed"):
                undo = [{"folder": all_mail, "msgids": mids, "action": "label", "target": here},
                        {"folder": all_mail, "msgids": mids, "action": "unlabel", "target": target}]
            elif mids:
                op = put_back_from(target)
                undo = [op] if op else []
        elif action in ("label", "unlabel"):
            if action == "unlabel" and target == folder:
                move(all_mail)
                undo = [{"folder": all_mail, "msgids": mids, "action": "label", "target": target}]
            else:
                op = "+X-GM-LABELS" if action == "label" else "-X-GM-LABELS"
                _check(*conn.uid("STORE", uset, op, f"({_label_arg(target)})"), "Labelling")
                undo = [{"folder": folder, "msgids": mids, "action": _INVERSE[action], "target": target}]
        elif action in ("important", "unimportant"):
            op = "+X-GM-LABELS" if action == "important" else "-X-GM-LABELS"
            _check(*conn.uid("STORE", uset, op, "(\\Important)"), "Marking important")
            undo = [{"folder": folder, "msgids": mids, "action": _INVERSE[action]}]
        elif action in ("star", "unstar"):
            _check(*conn.uid("STORE", uset, "+FLAGS" if action == "star" else "-FLAGS", "(\\Flagged)"), "Starring")
            undo = [{"folder": folder if kind != "starred" else all_mail, "msgids": mids, "action": _INVERSE[action]}]
        elif action in ("read", "unread"):
            _check(*conn.uid("STORE", uset, "+FLAGS" if action == "read" else "-FLAGS", "(\\Seen)"), "Marking")
            undo = [{"folder": folder, "msgids": mids, "action": _INVERSE[action]}]
        elif action == "spam":
            move(spam)
            op = put_back_from(spam)
            undo = [op] if op else []
        elif action in ("notspam", "restore"):
            move("INBOX")
            undo = [{"folder": "INBOX", "msgids": mids, "action": "spam" if kind == "spam" else "trash"}]
        elif action == "trash":
            move(trash)
            op = put_back_from(trash) or {"folder": trash, "msgids": mids, "action": "move", "target": all_mail}
            undo = [op]
        elif action == "archive":
            move(all_mail)
            op = put_back_from(all_mail)
            undo = [op] if op else []
        elif action == "delete_forever":
            if kind not in ("trash", "spam", "drafts"):
                raise ValueError("Delete forever works from Trash, Spam or Drafts only")
            _check(*conn.uid("STORE", uset, "+FLAGS", "(\\Deleted)"), "Deleting")
            _check(*conn.uid("EXPUNGE", uset), "Deleting")
        return {"ok": True, "count": len(u), "undo": [x for x in undo if x and x.get("msgids")]}

    return _run(work)


def run_undo(ops: List[dict]) -> dict:
    n = 0
    for op in ops or []:
        r = act(op["folder"], None, op["action"], op.get("target", ""), msgids=[str(m) for m in op.get("msgids", [])])
        n += r["count"]
    return {"ok": True, "count": n}


def label_by_msgid(msgids: List[str], add: List[str] = (), remove: List[str] = (),
                   unread: Optional[bool] = None) -> int:
    """Used by snooze/filters: label changes on messages wherever they are."""
    def work(conn):
        all_mail = _folder_of(conn, "all")
        _select(conn, all_mail)
        u = _uids_for_msgids(conn, msgids)
        if not u:
            return 0
        uset = _uidset(u)
        for lab in add:
            conn.uid("STORE", uset, "+X-GM-LABELS", f"({_label_arg(lab)})")
        for lab in remove:
            conn.uid("STORE", uset, "-X-GM-LABELS", f"({_label_arg(lab)})")
        if unread is not None:
            conn.uid("STORE", uset, "-FLAGS" if unread else "+FLAGS", "(\\Seen)")
        return len(u)

    return _run(work)


def ensure_label(name: str) -> str:
    def work(conn):
        lid = utf7_encode(name)
        if lid not in {f["id"] for f in (_folders_cache or _folders(conn))}:
            conn.create(_q(lid))
            _folders(conn)
        return lid

    return _run(work)


def snooze_move(folder: str, uids: List[int]) -> List[dict]:
    """Take messages out of their folder into the Snoozed label. Returns what the
    snooze table needs to bring them back to the same place later."""
    lid = ensure_label(SNOOZE_LABEL)

    def work(conn):
        kind = _kind_of(conn, folder)
        _select(conn, folder)
        uset = _uidset(uids)
        typ, data = conn.uid("FETCH", uset, "(UID X-GM-MSGID X-GM-THRID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
        rows = []
        source = folder if kind in ("inbox", "label") else "INBOX"
        for e in _parse_fetch(data if typ == "OK" else []):
            h = email.message_from_bytes(e["body"] or b"", policy=email.policy.default)
            frm = (_addr_list(_hdr(h, "From")) or [{"name": "", "email": ""}])[0]
            rows.append({"msgid": _num(e["meta"], rb"X-GM-MSGID"), "thread_id": _num(e["meta"], rb"X-GM-THRID"),
                         "subject": _hdr(h, "Subject"), "from": frm.get("name") or frm.get("email"),
                         "source": source})
        if kind in ("inbox", "label"):
            _check(*conn.uid("MOVE", uset, _q(lid)), "Snoozing")
        else:
            _check(*conn.uid("STORE", uset, "+X-GM-LABELS", f"({_label_arg(lid)})"), "Snoozing")
            conn.uid("STORE", uset, "-X-GM-LABELS", "(\\Inbox)")
        return [r for r in rows if r["msgid"]]

    return _run(work)


def new_inbox_messages(since_uid: int, validity: str) -> dict:
    """For the automation loop: inbox messages newer than since_uid.
    A changed UIDVALIDITY resets to 'only from now on'."""
    def work(conn):
        exists, v = _select(conn, "INBOX", readonly=True)
        typ, data = conn.uid("SEARCH", "ALL") if exists else ("OK", [b""])
        all_uids = sorted(int(x) for x in (data[0] or b"").split())
        top = all_uids[-1] if all_uids else 0
        if v != validity:
            return {"validity": v, "last_uid": top, "messages": []}
        new = [u for u in all_uids if u > since_uid][-200:]
        msgs = []
        if new:
            typ, data = conn.uid("FETCH", _uidset(new),
                                 "(UID X-GM-MSGID X-GM-THRID BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT LIST-ID "
                                 "PRECEDENCE AUTO-SUBMITTED MESSAGE-ID)])")
            for e in _parse_fetch(data if typ == "OK" else []):
                h = email.message_from_bytes(e["body"] or b"", policy=email.policy.default)
                msgs.append({"uid": int(_num(e["meta"], rb"UID") or 0), "msgid": _num(e["meta"], rb"X-GM-MSGID"),
                             "thread_id": _num(e["meta"], rb"X-GM-THRID"),
                             "from": (_addr_list(_hdr(h, "From")) or [{"email": ""}])[0],
                             "subject": _hdr(h, "Subject"), "message_id": _hdr(h, "Message-ID"),
                             "bulk": bool(_hdr(h, "List-Id") or _hdr(h, "Precedence").lower() in ("bulk", "list", "junk")
                                          or (_hdr(h, "Auto-Submitted") or "no").lower() != "no")})
        return {"validity": v, "last_uid": top, "messages": msgs}

    return _run(work)


def search_msgids(folder: str, query: str, uid_from: int = 0) -> List[str]:
    """Message ids in folder matching a Gmail query (optionally only uid ≥ uid_from)."""
    def work(conn):
        _select(conn, folder, readonly=True)
        u = _search(conn, query)
        if uid_from:
            u = [x for x in u if x >= uid_from]
        return _msgids_for(conn, u[:2000]) if u else []

    return _run(work)


# ── compose ──────────────────────────────────────────────────────────────────
_EMAIL_RE = re.compile(r"[^@\s<>\"]+@[^@\s<>\"]+\.[^@\s<>\"]+")


def _clean_addrs(value: str) -> List[str]:
    out = []
    for name, addr in getaddresses([value or ""]):
        addr = addr.strip()
        if not addr:
            continue
        if not _EMAIL_RE.fullmatch(addr):
            raise ValueError(f"Not a valid email address: {addr}")
        out.append(email.utils.formataddr((name, addr)) if name else addr)
    return out


def recipients(msg: EmailMessage) -> List[str]:
    vals = []
    for h in ("To", "Cc", "Bcc"):
        vals.extend(msg.get_all(h) or [])
    return [a for _, a in getaddresses([str(v) for v in vals]) if a]


_DATA_IMG = re.compile(r"""src=(["'])data:(image/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)\1""", re.I)


def build_message(to: str, cc: str, bcc: str, subject: str, body: str = "", body_html: str = "",
                  in_reply_to: str = "", references: str = "", files: Optional[List[dict]] = None,
                  quoted_html: str = "") -> EmailMessage:
    c = _cfg()
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr((c["from_name"], c["user"])) if c["from_name"] else c["user"]
    for hdr_name, val in (("To", to), ("Cc", cc), ("Bcc", bcc)):
        addrs = _clean_addrs(val)
        if addrs:
            msg[hdr_name] = ", ".join(addrs)
    msg["Subject"] = (subject or "").replace("\r", " ").replace("\n", " ")
    msg["Date"] = format_datetime(email.utils.localtime())
    msg["Message-ID"] = make_msgid(domain=(c["user"].split("@")[-1] or None))
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to.replace("\r", "").replace("\n", "")
        msg["References"] = f"{references} {in_reply_to}".strip().replace("\r", "").replace("\n", " ")
    from html import escape
    html = body_html or ("<div style=\"white-space:pre-wrap\">" + escape(body or "") + "</div>")
    if quoted_html:
        html += ("<br><div class=\"gmail_quote\"><blockquote class=\"gmail_quote\" style=\"margin:0 0 0 .8ex;"
                 "border-left:1px solid #ccc;padding-left:1ex\">" + quoted_html + "</blockquote></div>")
    # Pasted images arrive as data: URIs — send them as inline cid parts like Gmail.
    inline = []

    def to_cid(m):
        cid = make_msgid(domain="inline")[1:-1]
        try:
            inline.append((cid, m.group(2), base64.b64decode(re.sub(r"\s", "", m.group(3)))))
        except Exception:
            return m.group(0)
        return f'src="cid:{cid}"'

    html = _DATA_IMG.sub(to_cid, html)
    text = body or re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", _html_to_text(body_html or ""))).strip()
    msg.set_content(text or " ")
    msg.add_alternative(html, subtype="html")
    if inline:
        html_part = msg.get_payload()[-1]
        for cid, mime, data in inline:
            maintype, _, subtype = mime.partition("/")
            html_part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>")
    for f in files or []:
        maintype, _, subtype = (f.get("mime") or "application/octet-stream").partition("/")
        msg.add_attachment(f["data"], maintype=maintype or "application",
                           subtype=subtype or "octet-stream", filename=f["filename"])
    return msg


def smtp_send(raw: bytes) -> None:
    c = _cfg()
    if not configured():
        raise MailNotConfigured("Mail inbox is not configured")
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    rcpts = recipients(msg)
    if not rcpts:
        raise ValueError("Add at least one recipient")
    with smtplib.SMTP(c["smtp"], 587, timeout=60) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(c["user"], c["password"])
        s.send_message(msg, to_addrs=rcpts)  # strips Bcc; Gmail files the Sent copy itself


def delete_draft(draft_uid: int) -> None:
    def work(conn):
        drafts = _folder_of(conn, "drafts")
        if drafts:
            _select(conn, drafts)
            conn.uid("STORE", str(int(draft_uid)), "+FLAGS", "(\\Deleted)")
            conn.uid("EXPUNGE", str(int(draft_uid)))

    _run(work)


def save_draft(raw: bytes, draft_uid: Optional[int] = None) -> dict:
    def work(conn):
        drafts = _folder_of(conn, "drafts")
        if not drafts:
            raise RuntimeError("Drafts folder not found")
        typ, data = conn.append(_q(drafts), "(\\Draft \\Seen)", None, raw)
        _check(typ, data, "Saving draft")
        m = re.search(rb"APPENDUID \d+ (\d+)", data[0] or b"")
        if draft_uid:
            _select(conn, drafts)
            conn.uid("STORE", str(int(draft_uid)), "+FLAGS", "(\\Deleted)")
            conn.uid("EXPUNGE", str(int(draft_uid)))
        return {"ok": True, "uid": int(m.group(1)) if m else None, "folder": drafts}

    return _run(work)


if __name__ == "__main__":
    # Self-check for the pure parts (no network): python -m services.mail_inbox
    assert utf7_decode("&AOk-t&AOk-") == "été"
    assert utf7_encode("été") == "&AOk-t&AOk-"
    assert utf7_decode(utf7_encode("Rechnungen & Zahlung ₹")) == "Rechnungen & Zahlung ₹"
    assert _parse_list_line(b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"') == \
        {"id": "[Gmail]/Sent Mail", "name": "Sent Mail", "kind": "sent"}
    assert _parse_list_line(b'(\\HasNoChildren) "/" "INBOX"')["kind"] == "inbox"
    assert _parse_list_line(b'(\\HasChildren \\Noselect) "/" "[Gmail]"') is None
    assert _parse_list_line(b'(\\HasNoChildren) "/" Leads')["kind"] == "label"
    assert _parse_list_line(b'(\\HasNoChildren) "/" "Snoozed"')["kind"] == "snoozed"
    assert _label_arg("INBOX") == "\\Inbox" and _label_arg("\\Important") == "\\Important" and _label_arg("A B") == '"A B"'
    meta = (b'1 (UID 42 X-GM-THRID 99 X-GM-MSGID 777 X-GM-LABELS ("\\\\Inbox" "Big Deals" Leads \\Important) '
            b'FLAGS (\\Seen \\Flagged) BODYSTRUCTURE (("text" "plain" ("charset" "utf-8") NIL NIL "quoted-printable" 20 2 NIL NIL NIL NIL)'
            b'("application" "pdf" ("name" "q.pdf") NIL NIL "base64" 100 NIL ("attachment" ("filename" "q.pdf")) NIL NIL) "mixed" ("boundary" "x") NIL NIL NIL) '
            b'BODY[HEADER.FIELDS (FROM)] {10}')
    assert _labels_from(meta) == ["\\Inbox", "Big Deals", "Leads", "\\Important"], _labels_from(meta)
    s = _summary({"meta": meta, "body": b"From: =?utf-8?q?R=C3=A4j?= <r@x.com>\r\nSubject: Hi\r\n\r\n"})
    assert s["uid"] == 42 and s["msgid"] == "777" and s["starred"] and not s["unread"] and s["from"]["name"] == "Räj"
    assert s["labels"] == ["Big Deals", "Leads"] and s["important"] and s["in_inbox"]
    assert s["attachments"] == ["q.pdf"] and s["_snippet_part"][0] == "1", s
    assert snippet_from(b"Hello=20there=\r\n  friend\r\n> quoted", s["_snippet_part"][1]) == "Hello there friend"
    html_part = {"type": "text/html", "charset": "utf-8", "encoding": "base64"}
    assert snippet_from(base64.b64encode(b"<style>x{}</style><p>Hi &amp; bye</p>")[:48], html_part).startswith("Hi")
    multi = [(b'7 (UID 9 BODYSTRUCTURE (("application" "pdf" ("name" {5}', b'a.pdf'),
             (b') NIL NIL "base64" 10 NIL ("attachment" NIL) NIL NIL) "mixed" NIL NIL NIL NIL) BODY[HEADER.FIELDS (SUBJECT)] {15}',
              b'Subject: Quote\r\n'), b' FLAGS (\\Seen))']
    e = _parse_fetch(multi)
    assert len(e) == 1 and e[0]["body"].startswith(b"Subject: Quote"), e
    s2 = _summary(e[0])
    assert s2["uid"] == 9 and s2["subject"] == "Quote" and s2["attachments"] == ["a.pdf"] and not s2["unread"], s2
    raw = (b"From: a@x.com\r\nSubject: =?utf-8?b?4oK5IGJpbGw=?=\r\nList-Unsubscribe: <mailto:u@x.com>, <https://x.com/u>\r\n"
           b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\n"
           b"Content-Type: multipart/related; boundary=R\r\n\r\n--R\r\n"
           b"Content-Type: text/html; charset=utf-8\r\n\r\n<img src=\"cid:logo1\">hi\r\n--R\r\n"
           b"Content-Type: image/png\r\nContent-ID: <logo1>\r\nContent-Transfer-Encoding: base64\r\n\r\niVBO\r\n--R--\r\n"
           b"--B\r\nContent-Type: application/pdf; name=a.pdf\r\nContent-Disposition: attachment; filename=a.pdf\r\n"
           b"Content-Transfer-Encoding: base64\r\n\r\nJVBERg==\r\n--B--\r\n")
    p = parse_message(raw)
    assert p["subject"] == "₹ bill" and p["unsubscribe"] == {"url": "https://x.com/u", "mailto": "mailto:u@x.com"}
    assert "data:image/png;base64," in p["html"] and "cid:" not in p["html"]
    assert [a["filename"] for a in p["attachments"]] == ["a.pdf"] and p["text"] == "hi"
    try:
        _clean_addrs("not-an-email")
        raise AssertionError("bad address accepted")
    except ValueError:
        pass
    os.environ.update(MAIL_INBOX_USER="sales@mtm-store.com", MAIL_INBOX_APP_PASSWORD="x")
    png = base64.b64encode(b"\x89PNG fake").decode()
    m = build_message("A <a@x.com>", "", "b@y.com", "Re: hi\nBcc: evil@z.com", body_html=f'<p>Hi <b>there</b></p><img src="data:image/png;base64,{png}">',
                      in_reply_to="<1@x>", files=[{"data": b"%PDF", "mime": "application/pdf", "filename": "q.pdf"}])
    assert m["Subject"] == "Re: hi Bcc: evil@z.com" and m["In-Reply-To"] == "<1@x>"
    out = m.as_string()
    assert "q.pdf" in out and "data:image" not in out and "cid:" in out and "multipart/related" in out
    assert "Hi there" in m.get_body(("plain",)).get_content()
    assert sorted(recipients(m)) == ["a@x.com", "b@y.com"]
    assert build_query("from:x", "promotions") == "from:x category:promotions" and build_query("", "bogus") == ""
    assert build_query("", "primary") == "-category:promotions -category:social -category:updates -category:forums"
    print("mail_inbox self-check OK")
