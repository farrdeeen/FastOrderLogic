You are helping me update a background worker that is ALREADY installed on this Mac (it was set up earlier: script at ~/fol-mac-payments/fol_mac_worker.py, LaunchAgent "com.mtm.fol-mac-payments", config at ~/Library/Application Support/FOLMacPayments/config.json, credential in Keychain). Give me ONE step at a time, wait for my pasted output, check it, then continue.

Rules: never ask me to paste the credential, an OTP or a full SMS here. Do not edit the script. Use /usr/bin/python3 only. Do NOT change "live_banks" until step 6, and only exactly as step 6 says.

What changed: the Axis Bank parser did not recognise the real Axis SMS layout ("INR … credited" on one line, "A/c no. XX…" on the next, and "/Sent" at the end of the UPI remark). This version fixes that, and a --dry-run now asks the server even for banks not yet in live_banks. The server records nothing on a dry run.

1. Stop the worker:
   `launchctl bootout gui/$(id -u)/com.mtm.fol-mac-payments`
   ("No such process" is fine.)
2. Back up the old script, then replace it with EXACTLY the script at the bottom. Use a quoted heredoc so nothing gets expanded:
   `cp ~/fol-mac-payments/fol_mac_worker.py ~/fol-mac-payments/fol_mac_worker.py.bak`
   `cat > ~/fol-mac-payments/fol_mac_worker.py <<'EOF'` … script … `EOF`
   Check it: `/usr/bin/python3 -m py_compile ~/fol-mac-payments/fol_mac_worker.py && grep -c "VERIFIED 2026-11-26" ~/fol-mac-payments/fol_mac_worker.py` must print 1.
3. Check the receiving account: `grep -A1 '"axis"' "$HOME/Library/Application Support/FOLMacPayments/config.json"`. The Axis list must contain "2231" (my Axis SMS shows "A/c no. XX2231"). If it doesn't, fix only that value and validate with `/usr/bin/python3 -m json.tool "$HOME/Library/Application Support/FOLMacPayments/config.json"`.
4. Local parse check (prints no SMS text):
```
cd ~/fol-mac-payments && /usr/bin/python3 - <<'EOF'
import time, fol_mac_worker as w
for sender, body, ts in w.read_sms(time.time() - 3*86400):
    bank = next((b for b, rx in w.SENDERS.items() if rx.search(sender)), None)
    if bank:
        c = w.parse_sms(sender, body, ts)
        print(time.strftime("%d-%b %H:%M", time.localtime(ts)), bank,
              "PARSED utr=...%s amount=%.2f acct=%s" % (c.utr[-4:] if c.utr else "MISSING", c.paise/100, c.account) if c else "not a credit / unparsed")
EOF
```
   Expect the 26-Nov 15:28 Axis line to read `PARSED utr=...6657 amount=2391.00 acct=2231`.
5. Server dry run (records nothing, sends no WhatsApp):
   `cd ~/fol-mac-payments && /usr/bin/python3 fol_mac_worker.py --dry-run --once`
   Read the `request N: …` lines:
   - `would_approve (dry run)` → the match is exact and the server would approve it.
   - `review already_paid (dry run)` → the accountant already confirmed it manually. That's fine: it proves the double-credit guard.
   - `no_sms_yet` → the SMS for that UTR wasn't found or parsed. Stop and tell me.
   - `account_not_configured` → go back to step 3.
   - Anything else → stop and tell me.
6. ONLY if step 5 showed `would_approve` or `already_paid` for the Axis payment: set `"live_banks": ["axis"]` in config.json (leave icici/hdfc out) and validate the JSON. Otherwise leave it as `[]`.
7. Start the worker again:
   `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mtm.fol-mac-payments.plist`
   Check: `launchctl print gui/$(id -u)/com.mtm.fol-mac-payments | grep -E "state =|last exit"` shows running. Then wait about 70 seconds and run `tail -20 /tmp/fol-mac-payments.log`.
8. Summarise: the step 4 and step 5 results, and whether live_banks is now ["axis"] or []. Rollback if anything looks wrong: bootout (step 1), `cp ~/fol-mac-payments/fol_mac_worker.py.bak ~/fol-mac-payments/fol_mac_worker.py`, set live_banks back to [], then bootstrap (step 7).

## WORKER SCRIPT (fol_mac_worker.py) — copy exactly, do not modify
```python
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

VERSION = "1"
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
# SMS sender ids (the Messages "handle"), e.g. "AX-AXISBK-S", "VM-ICICIT", "JD-HDFCBK".
SENDERS = {"axis": re.compile(r"AXISBK", re.I), "icici": re.compile(r"ICICI[TB]", re.I),
           "hdfc": re.compile(r"HDFCBK", re.I)}


def parse_sms(sender: str, body: str, epoch: float) -> Optional[Credit]:
    """A recognised incoming credit, or None (not a bank, OTP, debit, unsupported)."""
    if not body or _OTP.search(body):
        return None
    bank = next((b for b, rx in SENDERS.items() if rx.search(sender or "")), None)
    if not bank or not any(w in body.lower() for w in ("credited", "received", "deposited")):
        return None
    if _DEBIT.search(body):
        return None  # "debited ... credited to beneficiary" style — not ours
    got = PARSERS[bank](body)
    if not got:
        return None
    paise, acct, ref = got
    return Credit(bank, ref, paise, acct, epoch,
                  hashlib.sha256(f"{sender}|{epoch}|{body}".encode()).hexdigest())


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
            "WHERE m.is_from_me = 0 AND m.date > ? ORDER BY m.date", (apple_ns,),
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


def run_cycle(server, cfg: dict, sms: list, dry_run: bool, now: float) -> dict:
    credits = [c for c in (parse_sms(s, b, e) for s, b, e in sms) if c]
    pending = server.call("GET", "/mac-payments/worker/pending") if server else cfg["_fixture_pending"]
    stats = {"sms": len(sms), "credits": len(credits), "pending": len(pending.get("requests", [])),
             "proposed": 0, "approved": 0}
    if not pending.get("enabled") and not dry_run:
        return stats
    for req, verdict, detail in decide(pending.get("requests", []), credits, cfg, now, dry_run):
        if verdict == "skip":
            log.info("request %s: %s", req["id"], detail)
            continue
        stats["proposed"] += 1
        if not server:
            log.info("request %s: WOULD PROPOSE (%s, offline fixtures)", req["id"], detail.bank)
            continue
        try:
            res = server.call("POST", "/mac-payments/worker/approve", {
                "request_id": req["id"], "version": req["version"], "utr": detail.utr,
                "amount_paise": detail.paise, "sms_epoch": detail.epoch,
                "sms_fingerprint": detail.fingerprint, "dry_run": dry_run,
            })
        except urllib.error.HTTPError as exc:
            log.warning("request %s: server said %s", req["id"], exc.code)
            continue
        stats["approved"] += res.get("outcome") == "approved"
        log.info("request %s: %s %s%s", req["id"], res.get("outcome"), res.get("reason") or "",
                 " (dry run)" if dry_run else "")
    return stats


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
    server = Server(cfg["base_url"], keychain_token())
    window = float(cfg.get("max_age_hours", 72)) * 3600
    while True:
        now = time.time()
        try:
            stats = run_cycle(server, cfg, read_sms(now - window), args.dry_run, now)
            server.call("POST", "/mac-payments/worker/heartbeat", {
                "info": f"v{VERSION} {'dry ' if args.dry_run else ''}" + " ".join(f"{k}={v}" for k, v in stats.items())})
        except sqlite3.OperationalError as exc:
            log.error("cannot read Messages (Full Disk Access?): %s", exc)
        except Exception as exc:  # keep running; launchd restarts us on a crash anyway
            log.error("cycle failed: %s", type(exc).__name__)
        if args.once:
            return
        time.sleep(int(cfg.get("poll_seconds", 60)))


if __name__ == "__main__":
    sys.exit(main())
```
