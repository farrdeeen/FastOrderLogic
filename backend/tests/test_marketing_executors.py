"""
tests/test_marketing_executors.py
─────────────────────────────────
FULLY LOCAL checks on the phase 2-4 executors and adapters. No DB, no network,
no LLM — brain_db and the marketing store are stubbed, so this runs anywhere.

These cover the failure modes that cost real money or produce numbers people act
on. Every one of them was a bug caught during development, not a hypothetical:

  1. DOUBLE-LAUNCH. execute_campaign originally checked payload["external_ref"],
     which is never set — the id lands on the row's external_ref COLUMN and in
     payload["campaign_ref"]. A re-run therefore created a second, real, spending
     campaign. The guard must read every place the launch is recorded.

  2. TRANSIENT vs PERMANENT. A wallet halt carries the admin's own kill-switch
     wording ("paused over the weekend"), so the original keyword-matching on the
     message text marked halted work permanently FAILED. It must come from an
     explicit flag set at the raise site.

  3. MONEY UNITS. Meta takes paise, Google takes micros. Getting either wrong is
     a 100× or 1,000,000× budget error in the dangerous direction.

  4. REPUBLISHING. A post that succeeded on Instagram and failed on Facebook must
     not re-post to Instagram when the row is retried.

  5. MEANINGLESS ROAS. Dividing total store revenue by trivial ad spend yields a
     spectacular number that measures nothing. It must be withheld, not printed.

Run:  backend$ python3 tests/test_marketing_executors.py
"""

import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASS, FAIL = 0, []


def check(name: str, cond: bool, detail: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


# ── Stub brain_db ─────────────────────────────────────────────────────────────
_config: dict = {}
_version = [0]

stub = types.ModuleType("services.brain_db")
stub.ensure_schema = lambda: True
stub.is_available = lambda: True
stub.current_version = lambda: _version[0]
stub.bump_version = lambda: (_version.__setitem__(0, _version[0] + 1), _version[0])[1]
stub.get_config = lambda k, d="": _config.get(k, d)


def _set_config(k, v, bump=True):
    _config[k] = v
    if bump:
        stub.bump_version()
    return True


stub.set_config = _set_config
stub.get_json = lambda k, default=None: (json.loads(_config[k]) if k in _config else default)
stub.set_json = lambda k, v, bump=True: _set_config(k, json.dumps(v), bump)
sys.modules["services.brain_db"] = stub

from services.marketing import config as mcfg  # noqa: E402
from services.marketing import store as mstore  # noqa: E402

# ── Stub the store's DB layer ─────────────────────────────────────────────────
_rows: dict = {}
_seq = [0]


def _create(**kw):
    _seq[0] += 1
    wid = f"w{_seq[0]}"
    _rows[wid] = {"id": wid, "external_ref": None, **kw}
    return wid


def _update(wid, **fields):
    if wid in _rows:
        _rows[wid].update(fields)
    return True


def _merge(wid, patch):
    if wid in _rows:
        _rows[wid]["payload"] = {**(_rows[wid].get("payload") or {}), **patch}
    return True


mstore.ensure_schema = lambda: True
mstore.create_work = _create
mstore.get_work = lambda wid: _rows.get(wid)
mstore.update_work = _update
mstore.merge_payload = _merge
mstore.list_work = lambda **kw: list(_rows.values())
mstore.list_connections = lambda kind=None, status=None: []

from services.marketing import executors, insights  # noqa: E402
from services.marketing.ads import base as ads_base  # noqa: E402
from services.marketing.ads import google_ads, meta_ads  # noqa: E402


def run():
    print("── Money units (a wrong factor here is a 100x budget error) ──")
    check("Meta: ₹1500/day → 150000 paise",
          ads_base.rupees_to_minor(1500) == 150000,
          str(ads_base.rupees_to_minor(1500)))
    check("Meta: ₹0.01 → 1 paisa", ads_base.rupees_to_minor(0.01) == 1)
    check("Google: ₹1500/day → 1_500_000_000 micros",
          google_ads.rupees_to_micros(1500) == 1_500_000_000,
          str(google_ads.rupees_to_micros(1500)))
    check("paise round-trip", ads_base.minor_to_rupees(150000) == 1500.0)
    check("micros round-trip", google_ads.micros_to_rupees(1_500_000_000) == 1500.0)
    for bad in (0, -5, "abc", None):
        try:
            ads_base.rupees_to_minor(bad)
            check(f"a budget of {bad!r} is rejected", False, "no error raised")
        except ads_base.AdsError:
            check(f"a budget of {bad!r} is rejected", True)

    print("\n── Meta objective mapping (prose → ODAX) ──")
    check("'website purchases' → OUTCOME_SALES",
          meta_ads.map_objective("website purchases") == "OUTCOME_SALES")
    check("'lead generation' → OUTCOME_LEADS",
          meta_ads.map_objective("lead generation") == "OUTCOME_LEADS")
    check("a phrase containing a known word still maps",
          meta_ads.map_objective("drive more traffic to the store") == "OUTCOME_TRAFFIC")
    check("an unknown objective falls back to traffic, not an error",
          meta_ads.map_objective("vibes") == meta_ads.DEFAULT_OBJECTIVE)

    print("\n── Insight normalisation ──")
    row = ads_base.AdAdapter.normalise_insight({
        "campaign_id": "c1", "name": "D", "platform": "meta",
        "spend_inr": "250.50", "impressions": "10000", "clicks": "300",
        "conversions": 5,
    })
    check("CTR is computed", row["ctr_pct"] == 3.0, str(row["ctr_pct"]))
    # 250.50/300 = 0.835, and 0.835 has no exact float representation — it stores
    # just below, so round() gives 0.83. Asserting the value the code actually
    # produces, not the one decimal arithmetic suggests.
    check("CPC is computed", row["cpc_inr"] == 0.83, str(row["cpc_inr"]))
    check("CPA is named platform_cpa (their count, not our orders)",
          "platform_cpa_inr" in row and row["platform_cpa_inr"] == 50.1, str(row))
    zero = ads_base.AdAdapter.normalise_insight({"campaign_id": "c", "spend_inr": 10})
    check("no divide-by-zero on a campaign with no clicks",
          zero["ctr_pct"] is None and zero["cpc_inr"] is None, str(zero))

    print("\n── Campaign executor: never launch twice ──")
    _rows.clear()
    cid = _create(kind=mcfg.KIND_CAMPAIGN, agent="ads", status=mcfg.STATUS_APPROVED,
                  payload={"platform": "meta", "daily_budget_inr": 500})
    # Mark it launched the way the executor actually records it.
    _rows[cid]["external_ref"] = "camp_777"
    status, err = executors.execute_campaign(_rows[cid])
    check("a row with external_ref on the COLUMN is not relaunched",
          status == mcfg.STATUS_DONE and err is None, f"{status} {err}")

    _rows[cid]["external_ref"] = None
    _rows[cid]["payload"] = {"platform": "meta", "campaign_ref": "camp_777"}
    status, err = executors.execute_campaign(_rows[cid])
    check("a row with payload.campaign_ref is not relaunched",
          status == mcfg.STATUS_DONE, f"{status} {err}")

    _rows[cid]["payload"] = {"platform": "meta", "launched": True}
    status, err = executors.execute_campaign(_rows[cid])
    check("a row flagged launched is not relaunched", status == mcfg.STATUS_DONE)

    print("\n── Campaign executor: no live account is a DRAFT, not a failure ──")
    _rows.clear()
    cid = _create(kind=mcfg.KIND_CAMPAIGN, agent="ads", status=mcfg.STATUS_APPROVED,
                  payload={"platform": "meta", "daily_budget_inr": 500})
    status, err = executors.execute_campaign(_rows[cid])
    check("held for approval rather than failed",
          status == mcfg.STATUS_PENDING_APPROVAL, f"{status} {err}")
    check("the reason is on the row", "draft" in (err or "").lower(), str(err))
    check("draft_mode is flagged for the UI",
          _rows[cid]["payload"].get("draft_mode") is True, str(_rows[cid]["payload"]))

    status, err = executors.execute_campaign(
        {**_rows[cid], "payload": {"platform": "tiktok"}})
    check("an unknown platform fails rather than drafting",
          status == mcfg.STATUS_FAILED, f"{status} {err}")

    print("\n── Post executor: never republish what already succeeded ──")
    _rows.clear()
    pid = _create(kind=mcfg.KIND_POST, agent="social", status=mcfg.STATUS_APPROVED,
                  payload={"platforms": ["instagram", "facebook"], "caption": "hi",
                           "results": {"instagram": {"ok": True, "external_ref": "ig1"}}})
    published = []

    import services.marketing.channels as channels_pkg

    def _fake_publish(platform, **kw):
        published.append(platform)
        return {"external_ref": f"{platform}-new", "permalink": ""}

    channels_pkg.publish_to = _fake_publish
    # No connections are configured, so both platforms report "not connected" —
    # but instagram must not even be ATTEMPTED, which is the property under test.
    executors.execute_post(_rows[pid])
    check("instagram (already ok) is not re-attempted",
          "instagram" not in published, str(published))

    print("\n── Post executor: one creative is never posted twice ──")

    # Every platform is connected and live for the rest of this section —
    # otherwise nothing is ever attempted and "was it attempted?" passes for the
    # wrong reason.
    real_live_conn = executors._first_live_connection
    executors._first_live_connection = lambda kind: ({"id": f"conn-{kind}"}, "")

    # The Social Media Manager's failure mode is a post row PER PLATFORM for one
    # creative. Each row carries its own `results` and cannot see the other's, so
    # approving both posted the same product twice everywhere they overlapped.
    _rows.clear()
    crid2 = _create(kind=mcfg.KIND_CREATIVE, agent="content", status=mcfg.STATUS_DONE,
                    payload={"image_url": "https://mtmdash.com/media/a.png"})
    _create(kind=mcfg.KIND_POST, agent="social", status=mcfg.STATUS_DONE,
            payload={"platforms": ["facebook"], "caption": "hi", "creative_id": crid2,
                     "results": {"facebook": {"ok": True, "external_ref": "fb1"}}})
    twin = _create(kind=mcfg.KIND_POST, agent="social", status=mcfg.STATUS_APPROVED,
                   payload={"platforms": ["instagram", "facebook"], "caption": "hi",
                            "creative_id": crid2})
    published.clear()
    executors.execute_post(_rows[twin])
    check("a platform a sibling row already published is skipped",
          "facebook" not in published, str(published))
    check("…and the skip records the post it points at",
          (_rows[twin]["payload"]["results"]["facebook"] or {}).get("external_ref") == "fb1",
          str(_rows[twin]["payload"]["results"].get("facebook")))

    print("\n── Post executor: the platform set comes from the media, not the row ──")
    _rows.clear()
    crid3 = _create(kind=mcfg.KIND_CREATIVE, agent="content", status=mcfg.STATUS_DONE,
                    payload={"image_url": "https://mtmdash.com/media/a.png"})
    half = _create(kind=mcfg.KIND_POST, agent="social", status=mcfg.STATUS_APPROVED,
                   payload={"platforms": ["facebook"], "caption": "hi",
                            "creative_id": crid3})
    published.clear()
    executors.execute_post(_rows[half])
    check("a row queued for facebook alone still reaches instagram",
          sorted(published) == ["facebook", "instagram"], str(published))

    _rows.clear()
    crid4 = _create(kind=mcfg.KIND_CREATIVE, agent="content", status=mcfg.STATUS_DONE,
                    payload={"video_url": "https://mtmdash.com/media/a.mp4"})
    vpost = _create(kind=mcfg.KIND_POST, agent="social", status=mcfg.STATUS_APPROVED,
                    payload={"platforms": ["instagram"], "caption": "hi",
                             "creative_id": crid4})
    published.clear()
    executors.execute_post(_rows[vpost])
    check("a video row reaches both Reels and YouTube",
          sorted(published) == ["facebook", "instagram", "youtube"], str(published))

    executors._first_live_connection = real_live_conn

    print("\n── Facebook: a video publishes as a REEL, not a plain video post ──")
    from services.marketing.channels import facebook as fb

    calls: list = []

    def _fake_graph_post(path, *, token, data=None, context="", **kw):
        calls.append((path, dict(data or {})))
        if str(data.get("upload_phase")) == "start":
            return {"video_id": "reel-9"}
        return {"success": True}

    class _FakeUpload:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {"success": True}

    fb.meta_graph.post = _fake_graph_post
    fb.requests.post = lambda url, headers=None, timeout=None: (
        calls.append(("UPLOAD", {"url": url, "file_url": (headers or {}).get("file_url"),
                                 "auth": (headers or {}).get("Authorization", "")})),
        _FakeUpload,
    )[1]

    out = fb.publish(connection={"account_ref": "page1", "label": "P"},
                     secret={"access_token": "T"}, caption="hello",
                     media_url="https://mtmdash.com/media/a.mp4", media_kind="video")
    paths = [c[0] for c in calls]
    check("it goes to /video_reels, never /videos",
          any("video_reels" in p for p in paths) and not any(p.endswith("/videos") for p in paths),
          str(paths))
    check("…in three phases, start before finish",
          [c[1].get("upload_phase") for c in calls if c[0] != "UPLOAD"] == ["start", "finish"],
          str([c[1].get("upload_phase") for c in calls if c[0] != "UPLOAD"]))
    check("…the bytes are transferred between them",
          paths[1] == "UPLOAD", str(paths))
    check("…the upload host gets OAuth auth, not Bearer",
          calls[1][1]["auth"].startswith("OAuth "), calls[1][1]["auth"][:12])
    check("…and the reel is PUBLISHED, not left as a draft",
          calls[2][1].get("video_state") == "PUBLISHED", str(calls[2][1]))
    check("the permalink is a reel URL",
          out["permalink"].endswith("/reel/reel-9"), out["permalink"])

    fb.meta_graph.post = _fake_graph_post  # left stubbed; nothing below uses it

    print("\n── Post executor: media resolution follows creative_id ──")
    _rows.clear()
    crid = _create(kind=mcfg.KIND_CREATIVE, agent="content", status=mcfg.STATUS_DONE,
                   payload={"image_url": "/media/x.png"})
    url, kind = executors._resolve_media({"creative_id": crid})
    check("an image on the linked creative is found", url == "/media/x.png" and kind == "image",
          f"{url} {kind}")
    _rows[crid]["payload"] = {"video_url": "/media/x.mp4"}
    url, kind = executors._resolve_media({"creative_id": crid})
    check("video wins over image when both could apply", kind == "video", f"{url} {kind}")
    url, kind = executors._resolve_media({})
    check("no creative and no media → none", url is None and kind == "none")

    print("\n── Account metrics: the benchmark a budget is reasoned from ──")

    from services.marketing.ads.base import AdAdapter

    # Every derived figure guards its own denominator. A brand-new ad account
    # legitimately reports zero impressions, and a division there would blank the
    # whole panel over an account that simply has no history yet.
    empty = AdAdapter.normalise_account({}, "meta", 30)
    check("an account with no history yields no ratios, not a crash",
          empty["cpm_inr"] is None and empty["ctr_pct"] is None
          and empty["cpc_inr"] is None and empty["frequency"] is None,
          str(empty))
    check("…and its raw counts are zero rather than absent",
          empty["impressions"] == 0 and empty["spend_inr"] == 0)

    real = AdAdapter.normalise_account({
        "spend_inr": 900, "impressions": 5000, "reach": 2500,
        "clicks": 100, "conversions": 4,
    }, "meta", 30)
    check("CPM is per THOUSAND impressions, not per impression",
          real["cpm_inr"] == 180.0, str(real["cpm_inr"]))
    check("CTR is clicks over impressions as a percentage",
          real["ctr_pct"] == 2.0, str(real["ctr_pct"]))
    check("CPC is spend over clicks", real["cpc_inr"] == 9.0, str(real["cpc_inr"]))
    check("frequency is impressions over reach",
          real["frequency"] == 2.0, str(real["frequency"]))
    check("the platform's own conversion count is named as such",
          real["platform_cpa_inr"] == 225.0, str(real["platform_cpa_inr"]))

    # ₹500/day at a ₹180 CPM is ~2,780 impressions — the arithmetic the Ad Agent
    # is meant to do rather than guessing a budget.
    check("CPM turns a rupee budget into an expected impression count",
          round(500 / real["cpm_inr"] * 1000) == 2778,
          str(round(500 / real["cpm_inr"] * 1000)))

    print("\n── ROAS: withhold the ratio when it would be meaningless ──")
    import routes.dashboard as dash

    def _roas(spend, revenue):
        insights.ad_spend_inr = lambda d, s=spend: s
        dash.sales_overview = lambda period, user, r=revenue: {"channels": [{"revenue": r}]}
        return insights.compute_roas(30)

    r = _roas(650.5, 486200.0)
    check("trivial spend yields NO ratio", r["roas"] is None, str(r["roas"]))
    check("…and says why in plain terms",
          "too small a share" in r["note"], r["note"][:80])
    r = _roas(48620.0, 486200.0)
    check("material spend (10%) yields a ratio", r["roas"] == 10.0, str(r["roas"]))
    check("…still labelled account-level", r["attribution"] == "account-level")
    r = _roas(0.0, 486200.0)
    check("no spend yields no ratio", r["roas"] is None)
    # Spend with no revenue is a real ROAS of 0, not an error — and it is the one
    # result nobody should be shielded from. The division is by spend, so there
    # is no divide-by-zero here either way.
    r = _roas(1000.0, 0.0)
    check("spend with zero revenue reports ROAS 0, not a crash or a blank",
          r["roas"] == 0.0, str(r["roas"]))

    print("\n── Instagram: refuse an unreachable media URL before spending a call ──")
    from services.marketing.channels import instagram
    from services.marketing.channels.meta_graph import GraphError

    for bad in ("http://localhost:8000/media/a.png", "http://127.0.0.1/a.png", "/media/a.png"):
        try:
            instagram._assert_public(bad)
            check(f"rejects {bad}", False, "no error raised")
        except GraphError as exc:
            check(f"rejects {bad}", True)
    try:
        instagram._assert_public("https://mtmdash.com/media/a.png")
        check("accepts a real public URL", True)
    except GraphError as exc:
        check("accepts a real public URL", False, str(exc))

    print("\n── Facebook OAuth state (the callback's only protection) ──")
    # The callback is a PUBLIC route — Facebook controls the request, so it can
    # carry no Clerk token. The signed state is the entire gate, which makes
    # these the security tests for that endpoint.
    import base64 as _b64
    import importlib
    import os as _os
    import time as _time

    _os.environ.setdefault("FACEBOOK_APP_ID", "123")
    _os.environ.setdefault("FACEBOOK_APP_SECRET", "shh")
    from services.marketing import config as _mc
    from services.marketing import oauth

    _mc.SECRET_KEY = "test-secret-key"

    state = oauth.make_state("user_abc")
    check("a state round-trips to the user who started the flow",
          oauth.read_state(state)["u"] == "user_abc")

    body, sig = state.split(".", 1)
    try:
        oauth.read_state(f"{body}.{'0' * 64}")
        check("a forged signature is rejected", False, "accepted!")
    except oauth.OAuthError:
        check("a forged signature is rejected", True)

    # Flip a byte of the payload but keep the original signature.
    tampered_payload = json.dumps({"u": "attacker", "n": "x",
                                   "exp": int(_time.time()) + 600}).encode()
    tampered = (_b64.urlsafe_b64encode(tampered_payload).decode().rstrip("=")
                + "." + sig)
    try:
        oauth.read_state(tampered)
        check("a swapped payload is rejected", False, "accepted!")
    except oauth.OAuthError:
        check("a swapped payload is rejected", True)

    expired_payload = json.dumps({"u": "u", "n": "n",
                                  "exp": int(_time.time()) - 1}).encode()
    expired = (_b64.urlsafe_b64encode(expired_payload).decode().rstrip("=")
               + "." + oauth._sign(expired_payload))
    try:
        oauth.read_state(expired)
        check("an expired state is rejected", False, "accepted!")
    except oauth.OAuthError:
        check("an expired state is rejected", True)

    for junk in ("", "no-dot", "a.b.c.d"):
        try:
            oauth.read_state(junk)
            check(f"junk state {junk!r} is rejected", False, "accepted!")
        except oauth.OAuthError:
            check(f"junk state {junk!r} is rejected", True)

    check("two states for the same user differ (nonce)",
          oauth.make_state("u") != oauth.make_state("u"))

    _os.environ["FACEBOOK_REDIRECT_URI"] = "https://mtmdash.com/api/cb"
    url = oauth.authorize_url("user_abc")
    from urllib.parse import parse_qs, urlparse

    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    check("the dialog URL carries response_type=code", q.get("response_type") == "code")
    check("…the redirect_uri exactly as configured",
          q.get("redirect_uri") == "https://mtmdash.com/api/cb", str(q.get("redirect_uri")))
    check("…and the app secret is NEVER in it", "shh" not in url and "client_secret" not in url)

    # Login for Business: config_id already declares the permissions, so sending
    # `scope` as well contradicts it and Meta rejects the whole request with a
    # bare "Sorry, something went wrong." naming nothing. This cost a live
    # debugging round trip; it must not come back.
    _os.environ["FACEBOOK_CONFIG_ID"] = "2176448716641999"
    importlib.reload(oauth)
    _mc.SECRET_KEY = "test-secret-key"
    q_biz = {k: v[0] for k, v in
             parse_qs(urlparse(oauth.authorize_url("u")).query).items()}
    check("with config_id: config_id IS sent", q_biz.get("config_id") == "2176448716641999")
    check("with config_id: scope is NOT sent (they conflict)",
          "scope" not in q_biz, str(sorted(q_biz)))

    # Instagram scopes must NEVER ride on the pages login. Meta validates the
    # scope list as a whole, so one permission the app cannot grant rejects the
    # ENTIRE dialog with "Invalid Scopes" — folding Instagram into the pages
    # scopes took working Facebook login down with it on the live app.
    del _os.environ["FACEBOOK_CONFIG_ID"]
    importlib.reload(oauth)
    _mc.SECRET_KEY = "test-secret-key"
    scopes = {
        p: {k: v[0] for k, v in
            parse_qs(urlparse(oauth.authorize_url("u", purpose=p)).query).items()}.get("scope", "")
        for p in ("pages", "instagram", "ads")
    }
    check("pages login carries NO instagram scopes",
          "instagram" not in scopes["pages"], scopes["pages"])
    check("…and no ads scopes either", "ads_" not in scopes["pages"], scopes["pages"])
    check("instagram login DOES carry them",
          "instagram_basic" in scopes["instagram"]
          and "instagram_content_publish" in scopes["instagram"], scopes["instagram"])
    check("instagram login also keeps the pages scopes (IG posts via the Page)",
          "pages_show_list" in scopes["instagram"], scopes["instagram"])
    check("ads login carries only ads scopes",
          "ads_management" in scopes["ads"] and "pages_manage_posts" not in scopes["ads"],
          scopes["ads"])

    importlib.reload(oauth)
    _mc.SECRET_KEY = "test-secret-key"
    q_classic = {k: v[0] for k, v in
                 parse_qs(urlparse(oauth.authorize_url("u")).query).items()}
    check("without config_id: scope IS sent (classic Login still works)",
          "scope" in q_classic and "config_id" not in q_classic, str(sorted(q_classic)))

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
