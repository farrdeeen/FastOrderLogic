"""Launcher checks with real child processes and real signatures: upgrade,
crash rollback, hang rollback, tampered/foreign/old releases refused, and the
repo's own release signature in sync. No network.

Run: python3 mac_worker/test_fol_mac_launcher.py
"""
import base64
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp())
os.environ["FOL_HOME"] = str(TMP / "home")
sys.path.insert(0, str(HERE))
import fol_mac_launcher as L  # noqa: E402

L.RESTART_GAP = 0
OSSL = "/usr/bin/openssl"


def keypair(name):
    key, pub = TMP / f"{name}.key", TMP / f"{name}.pub"
    subprocess.run([OSSL, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key)], check=True)
    subprocess.run([OSSL, "ec", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    return key, pub


RELEASE_KEY, RELEASE_PUB = keypair("release")
OTHER_KEY, _ = keypair("other")


def worker(version, body):
    return f'VERSION = "{version}"\nimport os, sys, time, pathlib\n{body}\n'.encode()


HEALTHY = ('pathlib.Path(os.environ["FOL_STATE_DIR"], "ok").write_text(f"{VERSION} {time.time()}")\n'
           "time.sleep(60)")


def release(script, key=RELEASE_KEY, tamper=False):
    f = TMP / "rel.py"
    f.write_bytes(script)
    sig = subprocess.run([OSSL, "dgst", "-sha256", "-sign", str(key), str(f)], check=True, capture_output=True).stdout
    if tamper:
        script = script.replace(b"time.sleep(60)", b"time.sleep(61)")
    return {"script_b64": base64.b64encode(script).decode(), "signature_b64": base64.b64encode(sig).decode()}


def wait(cond, secs=10):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_repo_release_is_signed():
    """Fails if fol_mac_worker.py changed without running sign_release.sh."""
    assert L.verify((HERE / "fol_mac_worker.py").read_bytes(), (HERE / "fol_mac_worker.py.sig").read_bytes(),
                    HERE / "release_pubkey.pem"), "run mac_worker/sign_release.sh"


def test_update_and_rollback():
    L.HOME.mkdir(parents=True)
    L.CURRENT.parent.mkdir(parents=True)
    L.CURRENT.write_bytes(worker(1, HEALTHY))
    L.PUBKEY.write_bytes(RELEASE_PUB.read_bytes())
    shipped, offered = [], {"r": release(worker(1, HEALTHY))}
    la = L.Launcher(lambda: offered["r"], shipped.extend)

    def tick(now=None):
        la.next_check = 0  # check every tick in the test
        la.tick(now or time.time())

    try:
        tick()
        assert la.child and L.current_version() == 1 and la.pending is None  # same version: nothing to do

        # Refused: tampered, foreign key, older version.
        for bad in (release(worker(5, HEALTHY), tamper=True), release(worker(5, HEALTHY), key=OTHER_KEY)):
            offered["r"] = bad
            tick()
            assert L.current_version() == 1 and la.pending is None
        assert sum("REJECTED: signature" in e["msg"] for e in shipped) == 2, shipped

        # Good upgrade: installed, judged healthy once v2 completes a cycle.
        offered["r"] = release(worker(2, HEALTHY))
        tick()
        assert L.current_version() == 2 and la.pending and la.pending[0] == 2
        assert wait(lambda: L.read_ok()[0] == 2)
        tick()
        assert la.pending is None and any("v2 is healthy" in e["msg"] for e in shipped)
        assert L.version_of(L.PREVIOUS.read_text()) == 1

        # A signed OLDER release (replay) is ignored.
        offered["r"] = release(worker(1, HEALTHY))
        tick()
        assert L.current_version() == 2

        # v3 crashes on start → three crashes → back to v2, v3 skipped for a day.
        offered["r"] = release(worker(3, "sys.exit(7)"))
        tick()
        assert L.current_version() == 3
        assert wait(lambda: (la.tick(time.time()) or True) and la.pending is None, 20)
        assert L.current_version() == 2 and any("crashed 3 times" in e["msg"] for e in shipped), shipped
        tick()
        assert L.current_version() == 2  # not re-installed within BAD_RETRY

        # v4 runs but never completes a cycle → rolled back after the health window.
        offered["r"] = release(worker(4, "time.sleep(60)"))
        tick()
        assert L.current_version() == 4
        la.tick(time.time() + L.HEALTH_WINDOW + 1)
        assert L.current_version() == 2 and any("did not complete a cycle" in e["msg"] for e in shipped)
        assert la.child and la.child.poll() is None  # the restored v2 is running

        # Log shipping keeps lines when the server is down.
        def down(_):
            raise OSError("down")
        la.send_log = down
        L.log("INFO", "kept while offline")
        la.next_flush = 0
        la.tick(time.time())
        assert any(e["msg"].endswith("kept while offline") for e in L._outbox)
    finally:
        la.stop()


if __name__ == "__main__":
    test_repo_release_is_signed()
    test_update_and_rollback()
    print("mac launcher: all checks passed")
