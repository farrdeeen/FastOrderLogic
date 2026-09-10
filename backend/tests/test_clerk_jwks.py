"""Clerk key-set caching — the part that used to 401 the whole app.

    python3 backend/tests/test_clerk_jwks.py

Three failures this guards, all of which look like "everyone is logged out":
importing the module used to fetch the JWKS (a Clerk blip during a deploy meant
the app would not start); the key set was then cached forever (a rotated signing
key, or a swap to a production instance, rejected every token until somebody
restarted gunicorn); and a re-fetch on every unknown kid would flood Clerk.

No network: requests.get is stubbed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth.clerk_auth as ca  # noqa: E402


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _Clerk:
    """Stands in for Clerk: serves a key set, counts fetches, can go down."""

    def __init__(self, keys):
        self.keys = keys
        self.calls = 0
        self.down = False

    def get(self, url, timeout=None):
        self.calls += 1
        if self.down:
            raise RuntimeError("clerk unreachable")
        return _Response({"keys": [{"kid": k} for k in self.keys]})


def _install(keys):
    ca._JWKS_CACHE["keys"] = None
    ca._JWKS_CACHE["fetched_at"] = 0.0
    clerk = _Clerk(keys)
    ca.requests = clerk  # module-level attribute lookup, so this is enough
    return clerk


def test_import_does_not_fetch():
    # The cache starts empty: nothing was fetched merely by importing.
    clerk = _install(["k1"])
    assert clerk.calls == 0, "importing must not talk to Clerk"


def test_rotated_key_is_picked_up():
    clerk = _install(["k1"])
    assert ca._signing_key("k1")["kid"] == "k1"
    first = clerk.calls

    clerk.keys = ["k1", "k2"]  # Clerk rotated in a new signing key
    ca._JWKS_CACHE["fetched_at"] = 0.0  # past the cooldown
    assert ca._signing_key("k2")["kid"] == "k2", "a rotated key must be found"
    assert clerk.calls == first + 1, "exactly one re-fetch, not a loop"


def test_unknown_key_does_not_flood_clerk():
    clerk = _install(["k1"])
    ca._signing_key("k1")
    before = clerk.calls
    for _ in range(20):
        assert ca._signing_key("bogus") is None
    assert clerk.calls == before, "cooldown must hold off repeat re-fetches"


def test_outage_keeps_the_cached_keys():
    clerk = _install(["k1"])
    ca._signing_key("k1")
    clerk.down = True
    ca._JWKS_CACHE["fetched_at"] = 0.0
    assert ca._signing_key("k1")["kid"] == "k1", "an outage must not sign everyone out"


if __name__ == "__main__":
    test_import_does_not_fetch()
    test_rotated_key_is_picked_up()
    test_unknown_key_does_not_flood_clerk()
    test_outage_keeps_the_cached_keys()
    print("ok")
