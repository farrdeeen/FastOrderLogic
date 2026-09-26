"""Solvo's WhatsApp line must reach every device-support turn.

Three places offer it and they must all quote the SAME link: the service/support
escalation footer, an installation / driver / RD-service answer (which is answered
from the training doc, never escalated, so it used to get no link at all), and the
review message that follows a dispatch slip.

DB-free and LLM-free: only the pure composers are exercised.

Run:  backend$ venv/bin/python tests/test_support_wa_link.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import chat_service as cs                      # noqa: E402
from services import dispatch_slip_service as dss            # noqa: E402

LINK = "https://wa.me/message/YWM7XQZDBAECD1"


def test_link_ships_without_an_env_var():
    # The env var was never set on the server, which is why no customer ever got
    # the link — the default has to carry it.
    assert cs._SUPPORT_WA_LINK == LINK, cs._SUPPORT_WA_LINK
    assert LINK in cs.support_wa_line("en")
    assert LINK in cs.support_wa_line("hi")
    assert "Solvo" in cs.support_wa_line("en")


def test_support_footer_carries_it_only_when_asked():
    assert LINK in cs._support_footer("en", include_wa_link=True)
    assert LINK not in cs._support_footer("en")
    # The phone numbers survive whatever happens to the wording blocks.
    assert cs._SUPPORT_PHONE in cs._support_footer("en", include_wa_link=True)


def test_installation_questions_are_recognised_as_support():
    for msg in ("rd service install kaise kare", "driver setup not working",
                "how to use this device", "management client configuration"):
        assert cs._is_support_query(msg), msg
    for msg in ("mantra mfs110 ka price kya hai", "mera order kab aayega"):
        assert not cs._is_support_query(msg), msg


def test_review_message_gets_the_link_appended():
    """_send_saved_reply_by_title must fold `suffix` into the saved reply's own
    text — the review reply itself lives in chat_saved_replies, so the link
    cannot be hardcoded into it."""
    sent = {}

    class _Row(dict):
        pass

    review = _Row({
        "id": 4, "title": "review", "message": "Thanks! Please leave us a review.",
        "media_url": None, "download_url": None, "relative_path": None,
        "file_name": None, "mime_type": None, "file_size": None,
    })

    class _Result:
        def mappings(self): return self
        def first(self): return review

    class _DB:
        def execute(self, *a, **k): return _Result()

    async def _fake_send_text(phone, message, **kw):
        sent["phone"], sent["message"] = phone, message
        return {"messages": [{"id": "wamid.test"}]}

    dss.send_text_message = _fake_send_text
    dss.save_message = lambda *a, **k: None

    out = asyncio.run(dss._send_saved_reply_by_title(
        _DB(), 1, "919999999999", "review", suffix=cs.support_wa_line(),
    ))
    assert out["sent"] is True, out
    assert "leave us a review" in sent["message"]
    assert LINK in sent["message"], sent["message"]

    # Idempotent: a saved reply that already names the link is not given it twice.
    review["message"] = f"Thanks! Support: {LINK}"
    asyncio.run(dss._send_saved_reply_by_title(
        _DB(), 1, "919999999999", "review", suffix=cs.support_wa_line(),
    ))
    assert sent["message"].count(LINK) == 1, sent["message"]


if __name__ == "__main__":
    failed = []
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✅ {name}")
            except AssertionError as exc:
                failed.append(name)
                print(f"  ❌ {name}  {exc}")
    print(f"\n{'FAILED: ' + ', '.join(failed) if failed else 'all support-link checks passed'}")
    sys.exit(1 if failed else 0)
