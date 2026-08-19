"""Picking an already-published FB/IG post and forwarding it to a chat.

DB-free: store.list_work / store.get_work are stubbed, so this exercises the
selection and caption rules without touching MySQL.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.marketing import posts as mkt_posts  # noqa: E402
from services.marketing import store  # noqa: E402

ROWS = [
    {   # live on both, image
        "id": "w1", "kind": "post", "title": "Kurta launch",
        "created_at": "2026-08-01", "updated_at": "2026-08-01",
        "payload": {
            "caption": "New cotton Kurta in 5 colours",
            "image_url": "/media/marketing/a.jpg",
            "results": {
                "facebook": {"ok": True, "permalink": "https://fb.com/1", "external_ref": "1"},
                "instagram": {"ok": True, "permalink": "https://ig.com/1", "external_ref": "2"},
            },
        },
    },
    {   # instagram only, video, and payload nested under the approval gate's
        # "arguments" key — the shape effective_payload exists to flatten
        "id": "w2", "kind": "post", "title": "Saree reel",
        "created_at": "2026-08-02", "updated_at": "2026-08-02",
        "payload": {"arguments": {
            "caption": "Silk Saree reel",
            "video_url": "/media/reels/b.mp4",
            "results": {
                "instagram": {"ok": True, "permalink": "https://ig.com/2"},
                "facebook": {"ok": False, "error": "token expired"},
            },
        }},
    },
    {   # published but text-only — nothing to forward
        "id": "w3", "kind": "post", "title": "Notice",
        "created_at": "2026-08-03", "updated_at": "2026-08-03",
        "payload": {"caption": "Shop closed Monday",
                    "results": {"facebook": {"ok": True, "permalink": "https://fb.com/3"}}},
    },
    {   # composed by a staffer in the Compose tab, not by an agent — manual_post
        # writes the same row shape, so it must be pickable too
        "id": "w5", "kind": "post", "title": "Lehenga in store now",
        "created_at": "2026-08-05", "updated_at": "2026-08-05",
        "payload": {
            "caption": "Lehenga in store now", "manual": True,
            "posted_by": "staff@mtm", "image_url": "/media/marketing/manual/c.jpg",
            "results": {"facebook": {"ok": True, "connection": "MTM Page",
                                     "permalink": "https://fb.com/5"}},
        },
    },
    {   # never published
        "id": "w4", "kind": "post", "title": "Draft",
        "created_at": "2026-08-04", "updated_at": "2026-08-04",
        "payload": {"caption": "Kurta draft", "image_url": "/media/x.jpg", "results": {}},
    },
]


BOARD = {"version": 1, "rows": ROWS}


def _install_stub():
    store.list_work = lambda **kw: list(BOARD["rows"])
    store.get_work = lambda wid: next((r for r in BOARD["rows"] if r["id"] == wid), None)
    store.board_version = lambda: BOARD["version"]
    BOARD["version"] = 1
    BOARD["rows"] = ROWS
    mkt_posts._index_cache.update({"version": -1, "entries": []})


def test_only_posts_live_on_that_platform_with_media():
    _install_stub()
    fb = {p["work_id"] for p in mkt_posts.list_published("facebook")}
    ig = {p["work_id"] for p in mkt_posts.list_published("instagram")}
    # w5 is a staff-composed post and belongs in the list; w2 failed on FB,
    # w3 has no media, w4 was never published.
    assert fb == {"w1", "w5"}, fb
    assert ig == {"w1", "w2"}, ig


def test_each_platform_carries_its_own_permalink():
    _install_stub()
    fb = next(p for p in mkt_posts.list_published("facebook") if p["work_id"] == "w1")
    ig = next(p for p in mkt_posts.list_published("instagram") if p["work_id"] == "w1")
    assert fb["permalink"] == "https://fb.com/1"
    assert ig["permalink"] == "https://ig.com/1"


def test_search_is_token_and_and_case_insensitive():
    _install_stub()
    assert [p["work_id"] for p in mkt_posts.list_published("instagram", "kurta")] == ["w1"]
    assert [p["work_id"] for p in mkt_posts.list_published("instagram", "SILK saree")] == ["w2"]
    # half-typed token still matches, and one wrong token drops the row
    assert [p["work_id"] for p in mkt_posts.list_published("instagram", "kurt")] == ["w1"]
    assert mkt_posts.list_published("instagram", "kurta saree") == []


def test_staff_composed_posts_are_pickable():
    _install_stub()
    staff = next(p for p in mkt_posts.list_published("facebook", "lehenga"))
    assert staff["work_id"] == "w5"
    assert staff["permalink"] == "https://fb.com/5"
    assert mkt_posts.get_published("w5", "facebook") is not None


def test_video_post_reports_its_kind_and_url():
    _install_stub()
    post = next(p for p in mkt_posts.list_published("instagram") if p["work_id"] == "w2")
    assert post["media_kind"] == "video"
    assert post["media_url"] == "/media/reels/b.mp4"


def test_get_published_refuses_a_platform_it_is_not_live_on():
    _install_stub()
    assert mkt_posts.get_published("w2", "facebook") is None
    assert mkt_posts.get_published("w2", "instagram")["permalink"] == "https://ig.com/2"
    assert mkt_posts.get_published("nope", "facebook") is None


def test_index_is_reused_until_the_board_version_moves():
    _install_stub()
    calls = {"n": 0}
    base = store.list_work

    def counted(**kw):
        calls["n"] += 1
        return base(**kw)

    store.list_work = counted

    mkt_posts.list_published("facebook")
    mkt_posts.list_published("instagram", "kurta")
    mkt_posts.list_published("facebook", "lehenga")
    assert calls["n"] == 1, "the board was re-scanned while its version stood still"

    # A new post bumps mkt_meta.version, and the very next read must see it.
    BOARD["rows"] = ROWS + [{
        "id": "w6", "kind": "post", "title": "Dupatta drop",
        "created_at": "2026-08-06", "updated_at": "2026-08-06",
        "payload": {"caption": "Dupatta drop", "image_url": "/media/d.jpg",
                    "results": {"facebook": {"ok": True, "permalink": "https://fb.com/6"}}},
    }]
    BOARD["version"] = 2
    assert [p["work_id"] for p in mkt_posts.list_published("facebook", "dupatta")] == ["w6"]
    assert calls["n"] == 2


def test_entries_carry_a_prebuilt_lowercase_haystack():
    _install_stub()
    post = next(p for p in mkt_posts.list_published("facebook") if p["work_id"] == "w1")
    # The picker ranks against this in the browser, so it must arrive ready to use.
    assert post["search_text"] == post["search_text"].lower()
    assert "kurta" in post["search_text"]


def test_caption_keeps_the_whole_link_inside_whatsapps_limit():
    from routes.chat import _share_caption, WA_MEDIA_CAPTION_LIMIT

    link = "https://www.facebook.com/" + "9" * 40
    out = _share_caption("x" * 5000, link)
    assert len(out) == WA_MEDIA_CAPTION_LIMIT
    assert out.endswith(link)          # the URL is never the thing that gets cut
    assert _share_caption("Hello", link) == "Hello\n\n" + link
    assert _share_caption("", link) == link
    assert _share_caption("Hello", "") == "Hello"


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
    print("all ok")
