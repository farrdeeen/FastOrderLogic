#!/usr/bin/env python3
"""Mac Payment Approvals worker — runs on ONE designated Mac. Stdlib only.

Loop: read recent bank SMS from ~/Library/Messages/chat.db (read-only), parse
them with deterministic per-bank parsers, fetch pending requests from
FastOrderLogic over HTTPS, and POST an approval for each exact UTR match.
The backend rechecks everything under locks; this side only proposes.

What leaves the Mac: request id, UTR, amount in paise, SMS arrival time and a
sha256 of the SMS (for duplicate detection). Never the SMS text, never other
messages, never OTPs — those are dropped before parsing.

  python3 fol_mac_worker.py                       # live loop (LaunchAgent)
  python3 fol_mac_worker.py --dry-run --once      # real SMS + server, match only, nothing recorded
  python3 fol_mac_worker.py --fixtures DIR        # offline: DIR/sms.json + DIR/pending.json

Config: ~/Library/Application Support/FOLMacPayments/config.json (see README).
Credential: Keychain, service "fol-mac-payments", account "worker".
"""

import argparse
import collections
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import List, Optional

VERSION = "4"
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
CONFIG = Path.home() / "Library" / "Application Support" / "FOLMacPayments" / "config.json"
KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT = "fol-mac-payments", "worker"
APPLE_EPOCH = 978307200  # 2001-01-01 in unix seconds

log = logging.getLogger("fol-mac-worker")

# ── parsing ─────────────────────────────────────────────────────────────────
# Anything that smells like an OTP / login message is dropped before a parser
# ever sees it.
_OTP = re.compile(r"\b(otp|one[\s-]?time|verification code|passcode|password|cvv|\bpin\b)", re.I)
# Not "sent": Axis credit SMS end their UPI remark with "/Sent" (verified 2026-11-26).
_DEBIT = re.compile(r"\b(debited|spent|withdrawn|paid to|deducted)\b", re.I)
_AMT = r"(?:INR|Rs\.?|₹)\s*(?P<amt>[\d,]+(?:\.\d{1,2})?)(?!\d|\.\d)"
_ACCT = r"(?:A/?c|Acct|Account)\.?\s*(?:no\.?\s*)?[Xx*]+(?P<acct>\d{3,6})"
# A reference that is shown masked (XXXX5678, **5678) is incomplete: never matched.
_MASKED_REF = re.compile(r"(?:UPI|Ref|RRN|IMPS|NEFT)[^\n]{0,20}?[Xx*]{2,}\d{2,}", re.I)


@dataclass
class Credit:
    bank: str
    utr: Optional[str]      # None when the SMS shows no complete reference
    paise: int
    account: str            # account digits exactly as printed, e.g. "828"
    epoch: float
    fingerprint: str
    sender: str = ""        # the Messages handle, e.g. "AXISBK-S" — shown to accounts


def _to_paise(text: str) -> Optional[int]:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    if value <= 0 or value != value.quantize(Decimal("0.01")):
        return None
    return int(value * 100)


def _parse(pattern_credit, ref_patterns, bank):
    """Build a parser: the SMS must match `pattern_credit` (named groups amt,
    acct) and one of `ref_patterns` (group ref). Returns (paise, acct, ref)."""
    def parse(body: str):
        m = pattern_credit.search(body)
        if not m:
            return None
        paise = _to_paise(m.group("amt"))
        if paise is None:
            return None
        ref = None
        if not _MASKED_REF.search(body):
            for rp in ref_patterns:
                r = rp.search(body)
                if r:
                    ref = r.group("ref")
                    break
        return paise, m.group("acct"), ref
    parse.bank = bank
    return parse


# ponytail: formats below are from public examples, NOT yet checked against
# this business's real SMS. A bank is used for live approvals only once it is
# listed in config "live_banks" — add it after its redacted samples pass in
# tests/fixtures (see README "Verifying a bank").
PARSERS = {
    # VERIFIED 2026-11-26 against a real UPI credit (multi-line, no "to"):
    # "INR 2391.00 credited\nA/c no. XX1234\n26-11-26, 15:28:21 IST\nUPI/P2A/320037586657/NAME /SBIN/Sent - Axis Bank"
    # Older public form: "INR 5751.00 credited to A/c no. XX1234 on 25-11-26 ... Info- UPI/P2A/<rrn>/NAME/..."
    "axis": _parse(
        re.compile(_AMT + r"\s+credited\s+(?:to\s+)?" + _ACCT, re.I),
        [re.compile(r"\bUPI/P2[AM]/(?P<ref>\d{12})/"), re.compile(r"\b(?:IMPS|NEFT)/(?:P2A/)?(?P<ref>[A-Z0-9]{12,22})/")],
        "axis",
    ),
    # "ICICI Bank Acct XX828 credited with Rs 2,500.00 on 25-Nov-26; NAME credited. UPI:432112345678."
    # "ICICI Bank Account XX828 is credited with INR 2,500.00 on 25-Nov-26 from NAME. IMPS Ref no. 432112345678."
    "icici": _parse(
        re.compile(_ACCT + r"\s+(?:is\s+)?credited\s+with\s+" + _AMT, re.I),
        [re.compile(r"\bUPI[:\s]+(?P<ref>\d{12})\b"), re.compile(r"\b(?:IMPS|NEFT)\s+Ref\.?\s*no\.?\s*(?P<ref>[A-Z0-9]{12,22})\b", re.I)],
        "icici",
    ),
    # "Money Received - INR 2,500.00 in your HDFC Bank A/c xx8255 on 25-11-26 by UPI ID x@y (UPI Ref No 432112345678)."
    "hdfc": _parse(
        re.compile(r"(?:Money Received|deposited|credited)\D{0,20}?" + _AMT + r".{0,40}?" + _ACCT, re.I | re.S),
        [re.compile(r"\bUPI Ref\.?\s*No\.?\s*(?P<ref>\d{12})\b", re.I)],
        "hdfc",
    ),
}
# SMS sender ids (the Messages "handle"): the WHOLE handle must be a bank
# header — "AXISBK-S" (verified), "AX-AXISBK-S", "VM-ICICIT", "JD-HDFCBK". A
# substring match would let an iMessage from e.g. axisbk@icloud.com pose as the
# bank; read_sms() also keeps only service = 'SMS'.
SENDERS = {"axis": re.compile(r"(?:[A-Z]{2}-)?AXISBK(?:-[A-Z])?", re.I),
           "icici": re.compile(r"(?:[A-Z]{2}-)?ICICI[TB](?:-[A-Z])?", re.I),
           "hdfc": re.compile(r"(?:[A-Z]{2}-)?HDFCBK(?:-[A-Z])?", re.I)}


def bank_of(sender: str) -> Optional[str]:
    return next((b for b, rx in SENDERS.items() if rx.fullmatch((sender or "").strip())), None)


def parse_sms(sender: str, body: str, epoch: float) -> Optional[Credit]:
    """A recognised incoming credit, or None (not a bank, OTP, debit, unsupported)."""
    if not body or _OTP.search(body):
        return None
    bank = bank_of(sender)
    if not bank or not any(w in body.lower() for w in ("credited", "received", "deposited")):
        return None
    if _DEBIT.search(body):
        return None  # "debited ... credited to beneficiary" style — not ours
    got = PARSERS[bank](body)
    if not got:
        return None
    paise, acct, ref = got
    return Credit(bank, ref, paise, acct, epoch,
                  hashlib.sha256(f"{sender}|{epoch}|{body}".encode()).hexdigest(), sender.strip())


# ── matching ────────────────────────────────────────────────────────────────

def decide(requests: list, credits: List[Credit], cfg: dict, now: float, dry_run: bool = False) -> list:
    """For each pending request → ("propose", credit) or ("skip", reason).
    Arrival order does not matter: every cycle rescans the whole SMS window
    against every pending request."""
    max_age = float(cfg.get("max_age_hours", 72)) * 3600
    accounts = {b: {str(a) for a in v} for b, v in (cfg.get("accounts") or {}).items()}
    out = []
    for req in requests:
        hits = [c for c in credits if c.utr and c.utr == req["utr"] and now - c.epoch <= max_age]
        if not hits:
            out.append((req, "skip", "no_sms_yet"))
            continue
        if len({c.fingerprint for c in hits}) > 1:
            out.append((req, "skip", "duplicate_sms_for_utr"))  # manual
            continue
        c = hits[0]
        if c.account not in accounts.get(c.bank, set()):
            out.append((req, "skip", "account_not_configured"))
        elif c.bank not in set(cfg.get("live_banks") or []) and not dry_run:
            # A dry run may still ask the server: it checks everything and writes nothing.
            out.append((req, "skip", f"parser_not_verified:{c.bank}"))
        else:
            # Amount equality is decided by the server (and parks a mismatch for
            # review); proposing the SMS's own figure keeps one source of truth.
            out.append((req, "propose", c))
    return out


# ── Messages store ──────────────────────────────────────────────────────────

def _attributed_text(blob: Optional[bytes]) -> Optional[str]:
    """Ventura+ often leaves message.text NULL and keeps the body in the
    attributedBody typedstream. Pull the first NSString out of it."""
    if not blob or b"NSString" not in blob:
        return None
    rest = blob.split(b"NSString", 1)[1][5:]
    if not rest:
        return None
    if rest[0] == 0x81:
        length, start = int.from_bytes(rest[1:3], "little"), 3
    else:
        length, start = rest[0], 1
    return rest[start:start + length].decode("utf-8", "replace")


def read_sms(since_epoch: float, db_path: Path = CHAT_DB) -> list:
    """(sender, body, epoch) for inbound messages after since_epoch. Opened
    read-only through a URI, so nothing here can write to Messages."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        apple_ns = int((since_epoch - APPLE_EPOCH) * 1e9)
        rows = conn.execute(
            "SELECT h.id, m.text, m.attributedBody, m.date FROM message m "
            "LEFT JOIN handle h ON h.ROWID = m.handle_id "
            "WHERE m.is_from_me = 0 AND m.service = 'SMS' AND m.date > ? ORDER BY m.date", (apple_ns,),
        ).fetchall()
    finally:
        conn.close()
    return [(sender or "", body or _attributed_text(blob) or "", date / 1e9 + APPLE_EPOCH)
            for sender, body, blob, date in rows]


# ── server ──────────────────────────────────────────────────────────────────

def keychain_token() -> str:
    return subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


class Server:
    def __init__(self, base_url: str, token: str):
        if not base_url.startswith("https://"):
            raise SystemExit("base_url must be https://")
        self.base, self.token = base_url.rstrip("/"), token

    def call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:  # default context verifies TLS
            return json.loads(resp.read() or b"{}")


# Words a bank SMS template is made of. shape() keeps these and turns every
# other word (names, UPI ids, places) into X and every digit into 9, so an
# unrecognised format can be read in production without any customer data.
_VOCAB = set("""a c ac acct account no on to by from in with is has been the of for your you
dear customer inr rs credited debited received deposited transferred info upi imps neft rtgs
ref rrn utr txn transaction id p2a p2m axis icici hdfc bank ist avl bal balance available
sent not if call sms block via clear cleared amount fund funds total credit net mobile""".split())


def shape(body: str) -> str:
    """'INR 2391.00 credited\nA/c no. XX1234 ... UPI/P2A/3200.../NAME /SBIN' ->
    'INR 9999.99 credited | A/c no. XX9999 ... UPI/P2A/999.../X /X'."""
    out = re.sub(r"\d", "9", body.replace("\r", "").replace("\n", " | "))
    return re.sub(r"[A-Za-z]+", lambda m: m.group() if m.group().lower() in _VOCAB
                  or re.fullmatch(r"[Xx*]+", m.group()) else "X", out)


# Per process: what was already reported, so the shipped log says each thing once.
_reported_sms = set()
_last_reason = {}


def _scan(sms: list) -> tuple:
    """Parse everything; log (once) each bank SMS that LOOKS like a credit but
    no parser understood, or that has no full reference — a format change shows
    up here first. Logged: bank, time, length and, for an unrecognised one,
    its shape() — never the text."""
    credits, unparsed = [], 0
    for sender, body, epoch in sms:
        c = parse_sms(sender, body, epoch)
        bank = bank_of(sender)
        if c:
            credits.append(c)
            problem = None if c.utr else "credit without a full reference"
        elif (bank and body and not _OTP.search(body) and not _DEBIT.search(body)
              and any(w in body.lower() for w in ("credited", "received", "deposited"))):
            unparsed += 1
            problem = "credit-like SMS not recognised by the parser"
        else:
            continue
        key = hashlib.sha256(f"{sender}|{epoch}|{body}".encode()).hexdigest()
        if problem and key not in _reported_sms:
            _reported_sms.add(key)
            log.warning("%s %s at %s (%d chars)%s", bank, problem,
                        time.strftime("%d-%b %H:%M", time.localtime(epoch)), len(body),
                        "" if c else ": " + shape(body))
    return credits, unparsed


def run_cycle(server, cfg: dict, sms: list, dry_run: bool, now: float) -> dict:
    credits, unparsed = _scan(sms)
    pending = server.call("GET", "/mac-payments/worker/pending") if server else cfg["_fixture_pending"]
    stats = {"sms": len(sms), "credits": len(credits), "unparsed": unparsed,
             "pending": len(pending.get("requests", [])), "proposed": 0, "approved": 0}
    if not pending.get("enabled") and not dry_run:
        return stats
    for req, verdict, detail in decide(pending.get("requests", []), credits, cfg, now, dry_run):
        if verdict == "skip":
            if _last_reason.get(req["id"]) != detail:  # say it once, not every minute
                _last_reason[req["id"]] = detail
                log.info("request %s: %s", req["id"], detail)
            continue
        _last_reason.pop(req["id"], None)
        stats["proposed"] += 1
        if not server:
            log.info("request %s: WOULD PROPOSE (%s, offline fixtures)", req["id"], detail.bank)
            continue
        try:
            res = server.call("POST", "/mac-payments/worker/approve", {
                "request_id": req["id"], "version": req["version"], "utr": detail.utr,
                "amount_paise": detail.paise, "sms_epoch": detail.epoch,
                "sms_fingerprint": detail.fingerprint, "dry_run": dry_run,
                # Where it came from, so the accounts note can show it (fraud check).
                "sms_sender": detail.sender, "sms_bank": detail.bank, "sms_account": detail.account,
            })
        except urllib.error.HTTPError as exc:
            log.warning("request %s: server said %s", req["id"], exc.code)
            continue
        stats["approved"] += res.get("outcome") == "approved"
        log.info("request %s: %s %s%s", req["id"], res.get("outcome"), res.get("reason") or "",
                 " (dry run)" if dry_run else "")
    return stats


class ShipHandler(logging.Handler):
    """Keeps log lines for the next heartbeat, so they can be read in
    production (dashboard card). Lines carry request ids, outcomes, banks and
    error types only — the same as the local log. Survives a down server."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.buf = collections.deque(maxlen=500)

    def emit(self, record):
        self.buf.append({"at": record.created, "level": record.levelname[:8], "msg": record.getMessage()[:300]})

    def take(self, n=200):
        return [self.buf.popleft() for _ in range(min(n, len(self.buf)))]

    def put_back(self, events):
        for e in reversed(events):
            self.buf.appendleft(e)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="match only; the server records nothing")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--fixtures", type=Path, help="offline: DIR/sms.json + DIR/pending.json, no network")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    if args.fixtures:
        cfg = {**cfg, **json.loads((args.fixtures / "config.json").read_text())} if (args.fixtures / "config.json").exists() else cfg
        cfg["_fixture_pending"] = json.loads((args.fixtures / "pending.json").read_text())
        now = time.time()
        # A negative timestamp in a fixture means "that many seconds ago".
        sms = [(s, b, e if e > 0 else now + e) for s, b, e in json.loads((args.fixtures / "sms.json").read_text())]
        print(json.dumps(run_cycle(None, cfg, sms, True, now)))
        return
    ship = ShipHandler()
    log.addHandler(ship)
    server = Server(cfg["base_url"], keychain_token())
    window = float(cfg.get("max_age_hours", 72)) * 3600
    log.info("worker v%s started%s; live banks: %s", VERSION, " (DRY RUN)" if args.dry_run else "",
             ", ".join(cfg.get("live_banks") or []) or "none")
    while True:
        now = time.time()
        stats = None
        try:
            stats = run_cycle(server, cfg, read_sms(now - window), args.dry_run, now)
            # Tells the launcher this version works (see fol_mac_launcher.py).
            if os.environ.get("FOL_STATE_DIR") and not args.dry_run:
                (Path(os.environ["FOL_STATE_DIR"]) / "ok").write_text(f"{VERSION} {time.time()}")
        except sqlite3.OperationalError as exc:
            log.error("cannot read Messages (Full Disk Access?): %s", exc)
        except Exception as exc:  # keep running; launchd restarts us on a crash anyway
            log.error("cycle failed: %s", type(exc).__name__)
        # Heartbeat even after a failed cycle, so the error itself reaches the dashboard.
        events = ship.take()
        try:
            info = (" ".join(f"{k}={v}" for k, v in stats.items()) if stats else "cycle failed")
            server.call("POST", "/mac-payments/worker/heartbeat", {
                "info": f"v{VERSION} {'dry ' if args.dry_run else ''}{info}", "events": events})
        except Exception as exc:
            ship.put_back(events)
            logging.getLogger("fol-mac-worker-local").warning("heartbeat failed: %s", type(exc).__name__)
        if args.once:
            return
        time.sleep(int(cfg.get("poll_seconds", 60)))


if __name__ == "__main__":
    sys.exit(main())
