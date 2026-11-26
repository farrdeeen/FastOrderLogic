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
