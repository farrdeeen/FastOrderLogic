"""Which push failures retire a subscription, and which must not.

    python3 backend/tests/test_web_push_prune.py

Retiring too eagerly silently stops someone's notifications; retiring too little
is what the live log showed on 13 Aug 2026 — two subscriptions from an older
VAPID key failing on every push, forever. The response bodies below are the real
ones from that log.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.web_push_service import _is_permanently_dead as dead  # noqa: E402

FCM_403 = (
    "WebPushException: Push failed: 403 Forbidden | response=the VAPID "
    "credentials in the authorization header do not correspond to the "
    "credentials used to create the subscriptions."
)
MOZILLA_400 = (
    'WebPushException: Push failed: 400 Bad Request | '
    'response={"reason":"VapidPkHashMismatch"}'
)


def test_retires_what_can_never_succeed():
    assert dead(403, FCM_403)
    assert dead(400, MOZILLA_400)
    # The endpoint itself is gone — the case that already worked.
    assert dead(410, "Push failed: 410 Gone")
    assert dead(404, "Push failed: 404 Not Found")


def test_keeps_everything_retryable():
    # Same status codes, different cause: a bad payload or a passing refusal must
    # stay enabled, or one hiccup unsubscribes a working device.
    assert not dead(403, "Push failed: 403 Forbidden | response=quota exceeded")
    assert not dead(400, 'Push failed: 400 Bad Request | response={"reason":"BadTTL"}')
    assert not dead(413, "payload too large")
    assert not dead(500, "Push failed: 500 Internal Server Error")
    assert not dead(None, "connection timed out")
    assert not dead(None, "")


if __name__ == "__main__":
    test_retires_what_can_never_succeed()
    test_keeps_everything_retryable()
    print("✅ web push: dead-key subscriptions retire, retryable failures stay enabled")
