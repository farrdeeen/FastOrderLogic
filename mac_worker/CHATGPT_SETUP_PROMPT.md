You are helping me set up a background worker on this Mac (macOS, Apple Silicon or Intel). I am not a developer, so give me ONE step at a time: tell me exactly what to paste into Terminal, wait for me to paste back the output, check it, then move on. Do not skip ahead. If something fails, diagnose it from the output before suggesting anything else.

## What this is

My order system "FastOrderLogic" (backend: https://mtmdash.com/api) can auto-approve a customer payment when the bank's credit SMS matches the UTR and the amount exactly. This Mac receives my bank SMS through iPhone Text Message Forwarding. A small Python script (below, standard library only) runs here in the background. It:
- reads ~/Library/Messages/chat.db READ-ONLY,
- parses bank credit SMS (Axis, ICICI, HDFC),
- asks the backend for pending payment requests over HTTPS with a secret credential kept in the macOS Keychain,
- proposes approvals. The server re-checks everything itself.

Raw SMS text never leaves the Mac. The script sends only the request id, UTR, amount in paise, SMS time and a sha256 hash.

## Hard rules for you (ChatGPT)

1. NEVER ask me to paste the worker credential (starts with `macw_`), any OTP, or a full unredacted SMS into this chat. The credential goes into Keychain through a hidden prompt only.
2. Do NOT change the script's logic, regexes or matching rules. If a bank's SMS does not parse, tell me. The fix is made in the project, not here.
3. `live_banks` in the config stays EMPTY. That is deliberate: the bank parsers have not yet been verified against my real SMS, so the worker must only report, never approve. Do not add a bank to it, even if I ask, unless I tell you "the developer verified <bank>".
4. Use only the system Python at /usr/bin/python3. Install nothing (no pip, no Homebrew).

## Step-by-step plan (do these in order)

### Step 1 — Preconditions
- Run `sw_vers` and `/usr/bin/python3 -c "import sys,ssl;print(sys.executable, sys.version.split()[0], ssl.OPENSSL_VERSION)"`. If python3 asks to install the Command Line Tools, let me install them, then rerun.
- Remember the printed `sys.executable` path. I call it PYEXE below. It is usually `/Library/Developer/CommandLineTools/usr/bin/python3`.
- Check the backend is reachable: `curl -s -o /dev/null -w "%{http_code}\n" https://mtmdash.com/api/mac-payments/worker/pending`. Expect `401`, which means it is reachable and correctly asking for a credential.

### Step 2 — Messages forwarding
Walk me through it:
- iPhone (the one that receives the bank SMS): Settings → Apps → Messages → Text Message Forwarding → enable this Mac. The iPhone and the Mac must use the same Apple ID in Messages.
- Open Messages on this Mac and confirm a recent bank SMS is visible.
- Keep the Mac from sleeping: System Settings → Energy (or Battery → Options): prevent automatic sleep when the display is off. The Mac must stay logged in.

### Step 3 — Install the launcher, the release key and the worker
- `mkdir -p ~/fol-mac-payments/current ~/fol-mac-payments/previous ~/fol-mac-payments/state "$HOME/Library/Application Support/FOLMacPayments"`
- Have me create three files with EXACTLY the contents of the sections at the bottom. Use quoted heredocs (`cat > FILE <<'EOF'` … `EOF`) so nothing gets expanded:
  - `~/fol-mac-payments/fol_mac_launcher.py` ← LAUNCHER
  - `~/fol-mac-payments/release_pubkey.pem` ← RELEASE PUBLIC KEY
  - `~/fol-mac-payments/current/fol_mac_worker.py` ← WORKER SCRIPT
- Check each one with `shasum -a 256` against "Expected checksums", and run `/usr/bin/python3 -m py_compile ~/fol-mac-payments/fol_mac_launcher.py ~/fol-mac-payments/current/fol_mac_worker.py && echo OK`.
- From then on the launcher keeps the worker up to date on its own. It installs only releases signed by my developer's key and rolls back a bad one, so this Mac never needs manual script updates again.
- Write the config. Ask me for the receiving-account digits exactly as my bank SMS print them (e.g. "A/c XX1234" → "1234"; "Acct XX828" → "828"). My accounts are probably ICICI "828" and HDFC "8255", but I must confirm against a real SMS, and I need to give you my Axis digits. Then create `~/Library/Application Support/FOLMacPayments/config.json`:
```json
{
  "base_url": "https://mtmdash.com/api",
  "accounts": {"axis": ["<axis digits>"], "icici": ["828"], "hdfc": ["8255"]},
  "live_banks": [],
  "poll_seconds": 60,
  "max_age_hours": 72
}
```
Validate it with `/usr/bin/python3 -m json.tool "$HOME/Library/Application Support/FOLMacPayments/config.json"`.

### Step 4 — Full Disk Access
macOS blocks reading Messages without it.
- System Settings → Privacy & Security → Full Disk Access → "+" → press ⌘⇧G → paste PYEXE → Add → turn it ON.
- Add `/usr/bin/python3` the same way too (harmless, and avoids a known TCC quirk).
- Also add Terminal for the manual tests.
- Test: `/usr/bin/python3 -c "import sqlite3,os;c=sqlite3.connect('file:'+os.path.expanduser('~/Library/Messages/chat.db')+'?mode=ro',uri=True);print('messages:',c.execute('select count(*) from message').fetchone()[0])"`. A number means it worked. "unable to open database" or "authorization denied" means Full Disk Access is missing (quit and reopen Terminal after granting it).

### Step 5 — Check that my bank SMS parse (local only, nothing sent)
Run this. It prints only a parse summary per bank SMS from the last 7 days, never the message text:
```
cd ~/fol-mac-payments/current && /usr/bin/python3 - <<'EOF'
import time, fol_mac_worker as w
rows = w.read_sms(time.time() - 7*86400)
seen = 0
for sender, body, ts in rows:
    bank = w.bank_of(sender)
    if not bank:
        continue
    seen += 1
    c = w.parse_sms(sender, body, ts)
    kind = "PARSED" if c else ("skipped(otp/debit/other)" if (w._OTP.search(body) or w._DEBIT.search(body)) else "UNPARSED")
    print(time.strftime("%d-%b %H:%M", time.localtime(ts)), sender, bank, kind,
          ("utr=yes" if c and c.utr else "utr=MISSING") if c else "",
          ("amount=%.2f acct=%s" % (c.paise/100, c.account)) if c else "")
print("bank sms found:", seen, "of", len(rows), "messages")
EOF
```
- If "bank sms found: 0" but I do have bank SMS: show me how to find the sender names with `/usr/bin/python3 -c "import sqlite3,os;c=sqlite3.connect('file:'+os.path.expanduser('~/Library/Messages/chat.db')+'?mode=ro',uri=True);print(sorted({r[0] for r in c.execute('select id from handle') if not r[0].startswith(('+','1','9')) and '@' not in r[0]}))"`, then tell me to report them to my developer. Do NOT edit the script.
- If a credit SMS shows UNPARSED or utr=MISSING: tell me to hand my developer a REDACTED copy (names, VPAs and account digits replaced with X, but keeping the exact layout, punctuation, amount format and reference shape). Do not try to fix it yourself.
- Check that the acct values match what I put in config.json.

### Step 6 — Credential into Keychain
- I open https://mtmdash.com → Dashboard → Payment Recon tab → "Mac Payment Approvals" card → click "Issue" (or "Rotate"). This needs a Super Admin login. The credential is shown once.
- Run: `security add-generic-password -U -s fol-mac-payments -a worker -w`. It prompts (hidden input) twice; I paste the credential there, NOT in this chat. Then I click "Done" on the dashboard.
- Verify without revealing it: `security find-generic-password -s fol-mac-payments -a worker -w | cut -c1-5` should print `macw_`.

### Step 7 — Dry run against the real server (records nothing)
`cd ~/fol-mac-payments/current && /usr/bin/python3 fol_mac_worker.py --dry-run --once`
- Expected log lines look like `request N: no_sms_yet`, `request N: parser_not_verified:icici` or `request N: would_approve (dry run)`. With no lines at all, there are no pending requests, which is normal while the switch is OFF.
- If the Keychain asks "python3 wants to use your confidential information", click "Always Allow".
- Errors: `HTTP Error 401` → credential wrong or revoked (redo Step 6). `cannot read Messages` → Step 4. `CERTIFICATE_VERIFY_FAILED` → stop and tell me.
- Afterwards the dashboard card should show a fresh "Mac last check-in".

### Step 8 — Run it permanently (LaunchAgent)
- Create `~/Library/LaunchAgents/com.mtm.fol-mac-payments.plist` from the PLIST section below, replacing `__PYTHON__` with PYEXE and `__LAUNCHER__` with the absolute path of `~/fol-mac-payments/fol_mac_launcher.py` (expand ~ to my real home path, e.g. via `echo $HOME`). Check it with `plutil -lint`.
- `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mtm.fol-mac-payments.plist`
- Verify: `launchctl print gui/$(id -u)/com.mtm.fol-mac-payments | grep -E "state =|last exit"` → `state = running`. Then `sleep 70; tail -20 /tmp/fol-mac-payments.log`.
- If the log says it cannot read Messages while the Terminal test worked, Full Disk Access is missing for PYEXE itself (Step 4). Then `launchctl kickstart -k gui/$(id -u)/com.mtm.fol-mac-payments`.
- Reboot test: after a restart and login, the dashboard "Mac last check-in" should update within about 2 minutes.

### Step 9 — Hand-over summary
Give me a short summary: PYEXE, the config contents (no credential), which banks PARSED in Step 5, which were UNPARSED or missing a UTR (to send to my developer), and these commands:
- Health: `launchctl print gui/$(id -u)/com.mtm.fol-mac-payments | grep -E "state =|last exit"` and `tail -50 /tmp/fol-mac-payments.log`
- Restart: `launchctl kickstart -k gui/$(id -u)/com.mtm.fol-mac-payments`
- Stop / rollback: `launchctl bootout gui/$(id -u)/com.mtm.fol-mac-payments` and `security delete-generic-password -s fol-mac-payments -a worker`. Also turn the dashboard switch OFF and click Revoke. Manual WhatsApp "received" approval keeps working regardless.

Remind me: the dashboard switch stays OFF, and `live_banks` stays empty, until my developer has verified each bank's SMS format. Until then the worker only checks in and reports; it cannot approve anything.

---------------------------------------------------------------------
## Expected checksums (verify with `shasum -a 256 <file>`)
- ~/fol-mac-payments/fol_mac_launcher.py  28e7d3f5d6ed882f43749c9b5e099cf6504885fac375eb043e43be72c166f0cd
- ~/fol-mac-payments/release_pubkey.pem    303b2b40b2e2dced4540c7f7f91165c255b4ae44fdca92768c9e42ddcbb5f7b9
- ~/fol-mac-payments/current/fol_mac_worker.py  58b4805d647d2ee5e090ecb70218ceabfc760f2060f8f4f7b35b4d0d2672da47

---------------------------------------------------------------------
## PLIST (com.mtm.fol-mac-payments.plist)
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Install: see README.md. Replace __LAUNCHER__ with the absolute path of fol_mac_launcher.py
     and __PYTHON__ with the python3 that was granted Full Disk Access. The launcher runs
     the worker and keeps it updated (signed releases only). -->
<plist version="1.0">
<dict>
  <key>Label</key><string>com.mtm.fol-mac-payments</string>
  <key>ProgramArguments</key>
  <array>
    <string>__PYTHON__</string>
    <string>__LAUNCHER__</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>/tmp/fol-mac-payments.log</string>
  <key>StandardErrorPath</key><string>/tmp/fol-mac-payments.log</string>
</dict>
</plist>
```

---------------------------------------------------------------------
## RELEASE PUBLIC KEY (release_pubkey.pem) — copy exactly
```
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEZJi66v17NkC45AWTrcJwZ4Z0SKva
46jfUJLzUsaKmKMcGenTIYAgGndVNYefvGtdEJFS0PfYfAVzscbwugKYTg==
-----END PUBLIC KEY-----
```

---------------------------------------------------------------------
## LAUNCHER (fol_mac_launcher.py) — copy exactly, do not modify
```python
#!/usr/bin/env python3
"""Mac Payment Approvals launcher — installed ONCE, never auto-updated. Stdlib only.

The LaunchAgent runs this; it runs the worker (current/fol_mac_worker.py) and
keeps it up to date so nobody has to touch this Mac again:

  every CHECK_EVERY   GET /mac-payments/worker/release from FastOrderLogic
                      → install it ONLY if the signature verifies against
                        release_pubkey.pem (the private key never leaves the
                        developer's Mac, so the server cannot forge a release)
                        AND its VERSION is higher than the running one
                        (an old signed release cannot be replayed).
  after installing    the new worker must finish one full cycle (it writes
                      state/ok) within HEALTH_WINDOW, and must not crash 3
                      times — otherwise the previous version is restored and
                      the bad one is skipped for BAD_RETRY.

Everything it does goes to the dashboard's "Mac log" (POST /worker/log) and to
stdout (the LaunchAgent log). Keep this file small and boring: changing it
means another manual install.
"""

import base64
import collections
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

LAUNCHER_VERSION = "1"
HOME = Path(os.environ.get("FOL_HOME", Path.home() / "fol-mac-payments"))
CURRENT = HOME / "current" / "fol_mac_worker.py"
PREVIOUS = HOME / "previous" / "fol_mac_worker.py"
PUBKEY = HOME / "release_pubkey.pem"
STATE = HOME / "state"
CONFIG = Path.home() / "Library" / "Application Support" / "FOLMacPayments" / "config.json"
OPENSSL = "/usr/bin/openssl"
CHECK_EVERY = 15 * 60
HEALTH_WINDOW = 10 * 60
BAD_RETRY = 24 * 3600
RESTART_GAP = 30
TICK = 10

_outbox = collections.deque(maxlen=500)


def log(level: str, msg: str) -> None:
    line = f"launcher: {msg}"
    print(time.strftime("%Y-%m-%d %H:%M:%S"), level, line, flush=True)
    _outbox.append({"at": time.time(), "level": level, "msg": line[:300]})


def version_of(text: str):
    m = re.search(r'^VERSION = "(\d+)"', text or "", re.M)
    return int(m.group(1)) if m else None


def verify(script: bytes, signature: bytes, pubkey: Path = None) -> bool:
    """ECDSA P-256 / SHA-256 via macOS's own openssl. True only on 'Verified OK'."""
    with tempfile.TemporaryDirectory() as d:
        s, g = Path(d) / "s", Path(d) / "g"
        s.write_bytes(script)
        g.write_bytes(signature)
        r = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", str(pubkey or PUBKEY), "-signature", str(g), str(s)],
                           capture_output=True)
        return r.returncode == 0 and b"Verified OK" in r.stdout


def _bad() -> dict:
    try:
        return json.loads((STATE / "bad_versions.json").read_text())
    except Exception:
        return {}


def _mark_bad(version: int) -> None:
    bad = _bad()
    bad[str(version)] = time.time()
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "bad_versions.json").write_text(json.dumps(bad))


def current_version():
    return version_of(CURRENT.read_text()) if CURRENT.exists() else 0


def try_update(release: dict, now: float):
    """Install `release` if it is newer, signed and compiles. Returns the new
    version, or None. Never raises on a bad release — it only refuses it."""
    try:
        script = base64.b64decode(release["script_b64"])
        sig = base64.b64decode(release["signature_b64"])
        new_v = version_of(script.decode("utf-8"))
    except Exception:
        log("WARNING", "release unreadable — ignored")
        return None
    cur_v = current_version()
    if not new_v or new_v <= cur_v:
        return None
    if now - _bad().get(str(new_v), 0) < BAD_RETRY:
        return None
    if not verify(script, sig):
        log("ERROR", f"release v{new_v} REJECTED: signature does not verify — not installed")
        return None
    try:
        compile(script, "fol_mac_worker.py", "exec")  # syntax only; nothing is executed
    except SyntaxError:
        log("ERROR", f"release v{new_v} REJECTED: does not compile")
        return None
    PREVIOUS.parent.mkdir(parents=True, exist_ok=True)
    if CURRENT.exists():
        shutil.copy2(CURRENT, PREVIOUS)
    tmp = CURRENT.with_suffix(".new")
    tmp.write_bytes(script)
    os.replace(tmp, CURRENT)
    log("INFO", f"installed worker v{new_v} (was v{cur_v}); checking it is healthy")
    return new_v


def rollback(bad_version: int, why: str) -> None:
    _mark_bad(bad_version)
    if PREVIOUS.exists():
        shutil.copy2(PREVIOUS, CURRENT)
        log("ERROR", f"worker v{bad_version} {why} — rolled back to v{current_version()}")
    else:
        log("ERROR", f"worker v{bad_version} {why} — no previous version to roll back to")


def read_ok():
    """(version, epoch) the worker wrote after its last successful cycle."""
    try:
        v, t = (STATE / "ok").read_text().split()
        return int(v), float(t)
    except Exception:
        return None, 0.0


class Launcher:
    def __init__(self, fetch, send_log, python=sys.executable):
        self.fetch, self.send_log, self.python = fetch, send_log, python
        self.child = None
        self.started_at = 0.0
        self.pending = None      # (version, since, crashes)
        self.next_check = 0.0
        self.next_flush = 0.0

    def start(self, now):
        STATE.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "FOL_STATE_DIR": str(STATE)}
        self.child = subprocess.Popen([self.python, str(CURRENT)], env=env)
        self.started_at = now

    def stop(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(20)
            except subprocess.TimeoutExpired:
                self.child.kill()
        self.child = None

    def restart(self, now):
        self.stop()
        self.start(now)

    def tick(self, now):
        # 1. keep the worker running (with a gap, so a crash loop doesn't spin)
        if self.child is not None and self.child.poll() is not None:
            log("WARNING", f"worker v{current_version()} exited with code {self.child.returncode}")
            self.child = None
            if self.pending:
                v, since, crashes = self.pending
                self.pending = (v, since, crashes + 1)
                if crashes + 1 >= 3:
                    rollback(v, "crashed 3 times")
                    self.pending = None
        if self.child is None and now - self.started_at >= RESTART_GAP:
            self.start(now)

        # 2. judge a fresh install
        if self.pending:
            v, since, _ = self.pending
            ok_v, ok_t = read_ok()
            if ok_v == v and ok_t >= since:
                log("INFO", f"worker v{v} is healthy")
                self.pending = None
            elif now - since > HEALTH_WINDOW:
                rollback(v, f"did not complete a cycle within {HEALTH_WINDOW // 60} min")
                self.pending = None
                self.restart(now)

        # 3. look for a new release
        if not self.pending and now >= self.next_check:
            self.next_check = now + CHECK_EVERY
            try:
                new_v = try_update(self.fetch(), now)
            except Exception as exc:
                new_v = None
                print("release check failed:", type(exc).__name__, flush=True)
            if new_v:
                self.pending = (new_v, now, 0)
                self.restart(now)

        # 4. ship our own log lines
        if _outbox and now >= self.next_flush:
            batch = [_outbox.popleft() for _ in range(min(100, len(_outbox)))]
            try:
                self.send_log(batch)
            except Exception:
                for e in reversed(batch):
                    _outbox.appendleft(e)
                self.next_flush = now + 60


def main():
    cfg = json.loads(CONFIG.read_text())
    base = cfg["base_url"].rstrip("/")
    if not base.startswith("https://"):
        raise SystemExit("base_url must be https://")

    def call(method, path, body=None):
        token = subprocess.run(["security", "find-generic-password", "-s", "fol-mac-payments", "-a", "worker", "-w"],
                               check=True, capture_output=True, text=True).stdout.strip()
        req = urllib.request.Request(base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"{}")

    launcher = Launcher(lambda: call("GET", "/mac-payments/worker/release"),
                        lambda events: call("POST", "/mac-payments/worker/log", {"events": events}))

    def shutdown(*_):
        launcher.stop()
        sys.exit(0)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    log("INFO", f"launcher v{LAUNCHER_VERSION} started; worker v{current_version()}")
    while True:
        launcher.tick(time.time())
        time.sleep(TICK)


if __name__ == "__main__":
    main()
```

---------------------------------------------------------------------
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

VERSION = "3"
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


# Per process: what was already reported, so the shipped log says each thing once.
_reported_sms = set()
_last_reason = {}


def _scan(sms: list) -> tuple:
    """Parse everything; log (once) each bank SMS that LOOKS like a credit but
    no parser understood, or that has no full reference — a format change shows
    up here first. Only bank, time and length are logged, never the text."""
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
            log.warning("%s %s at %s (%d chars)", bank, problem,
                        time.strftime("%d-%b %H:%M", time.localtime(epoch)), len(body))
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
```
