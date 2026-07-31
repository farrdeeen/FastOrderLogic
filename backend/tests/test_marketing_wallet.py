"""
tests/test_marketing_wallet.py
──────────────────────────────
FULLY LOCAL checks on the shared AI wallet. No DB, no LLM: brain_db and the
marketing store are stubbed, so this runs anywhere.

Why this file exists at all — the wallet is one of exactly two places in the
marketing suite where a bug costs real money (the other is the autonomy gate,
covered in test_marketing_runtime.py). Everything else fails visibly; a broken
ceiling fails silently while the bill grows.

Covers:

  1. THE GUARD. Under the ceiling it passes; the kill switch, the global ceiling
     and a per-agent daily cap each stop it, and a cap on one agent must not
     stop another.

  2. THE AUTO-TRIP PERSISTS. Reaching the ceiling has to write the switch, not
     just raise — otherwise a restart silently resumes spending at a limit the
     admin already blew through.

  3. POLICY CLAMPING. A hand-mangled or half-written config row must degrade to
     safe defaults rather than handing the guard a ceiling it can't compare.

Run:  backend$ python3 tests/test_marketing_wallet.py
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


def raises(fn, exc):
    """(did_it_raise, message) — the guard's message is shown to the admin, so
    the tests assert on it as much as on the fact that it raised."""
    try:
        fn()
        return False, ""
    except exc as e:
        return True, str(e)


# ── Stub brain_db: in-memory config store with a bumpable version ─────────────
_config: dict[str, str] = {}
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
from services.marketing import wallet  # noqa: E402

# ── Stub the store's DB layer: an in-memory ledger ────────────────────────────
_ledger: list[dict] = []


def _fake_record(**kw):
    _ledger.append(kw)
    return "evt"


def _fake_total(since=None, agent=None):
    rows = _ledger
    if agent:
        rows = [r for r in rows if r.get("agent") == agent]
    if since:  # every stubbed row is "now", so a since filter keeps everything
        rows = list(rows)
    return sum(float(r.get("cost_inr") or 0) for r in rows)


mstore.ensure_schema = lambda: True
mstore.record_wallet_event = _fake_record
mstore.total_spend_inr = _fake_total


def reset(**policy):
    _ledger.clear()
    _config.clear()
    wallet._invalidate()
    base = {"kill_switch": False, "kill_reason": "", "ceiling_inr": 1000.0,
            "per_agent_caps": {}}
    base.update(policy)
    wallet.update_policy(base)


def run():
    print("── The guard ──")
    reset(ceiling_inr=1000.0)
    ok, _ = raises(lambda: wallet.guard("manager"), wallet.WalletHalted)
    check("passes under the ceiling", not ok)

    reset(kill_switch=True, kill_reason="admin paused everything")
    ok, msg = raises(lambda: wallet.guard("manager"), wallet.WalletHalted)
    check("manual kill switch halts", ok and "admin paused" in msg, msg)

    reset(ceiling_inr=100.0)
    _fake_record(agent="chat", kind="llm", cost_inr=150.0)
    ok, msg = raises(lambda: wallet.guard("content"), wallet.WalletHalted)
    check("global ceiling halts", ok and "ceiling" in msg.lower(), msg)
    check("…counting EVERY spender, not just the caller",
          wallet.get_policy()["kill_switch"],
          "chat spend alone should have tripped it")

    print("\n── The auto-trip has to persist ──")
    reset(ceiling_inr=50.0)
    _fake_record(agent="reels", kind="video", cost_inr=60.0)
    raises(lambda: wallet.guard("reels"), wallet.WalletHalted)
    stored = json.loads(_config[wallet.CONFIG_KEY])
    check("the tripped switch is written to config, not just raised",
          stored.get("kill_switch") is True, str(stored))
    check("…with the reason a restart can still show",
          "ceiling" in (stored.get("kill_reason") or "").lower(),
          str(stored.get("kill_reason")))
    # A fresh process reading that row must still be halted.
    wallet._invalidate()
    ok, _ = raises(lambda: wallet.guard("manager"), wallet.WalletHalted)
    check("a restarted worker is still halted", ok)

    print("\n── Per-agent daily caps ──")
    reset(ceiling_inr=100000.0, per_agent_caps={"ads": 5.0})
    _fake_record(agent="ads", kind="llm", cost_inr=6.0)
    ok, msg = raises(lambda: wallet.guard("ads"), wallet.WalletHalted)
    check("a capped agent is stopped", ok and "daily cap" in msg, msg)
    ok, _ = raises(lambda: wallet.guard("content"), wallet.WalletHalted)
    check("…and other agents keep running", not ok)
    check("the global switch is NOT tripped by an agent cap",
          not wallet.get_policy()["kill_switch"])

    print("\n── Policy clamping (a mangled row must fail safe) ──")
    reset()
    _config[wallet.CONFIG_KEY] = json.dumps(
        {"ceiling_inr": "not-a-number", "alert_at_pct": 9999,
         "per_agent_caps": {"ads": "abc", "nosuchagent": 5}, "kill_switch": "yes"}
    )
    wallet._invalidate()
    p = wallet.get_policy()
    check("a non-numeric ceiling falls back to the default",
          p["ceiling_inr"] == mcfg.DEFAULT_WALLET_CEILING_INR, str(p["ceiling_inr"]))
    check("alert_at_pct is clamped to 100", p["alert_at_pct"] == 100, str(p["alert_at_pct"]))
    check("an unparseable cap is dropped", "ads" not in p["per_agent_caps"], str(p["per_agent_caps"]))
    check("a cap for an unknown agent is dropped",
          "nosuchagent" not in p["per_agent_caps"], str(p["per_agent_caps"]))
    check("a truthy kill_switch string still halts", p["kill_switch"] is True)

    print("\n── Recording ──")
    reset()
    wallet.record(agent="content", kind="image", cost_usd=1.0)
    check("USD is converted to INR once, via config.usd_to_inr",
          abs(_ledger[-1]["cost_inr"] - mcfg.usd_to_inr(1.0)) < 1e-6,
          str(_ledger[-1]))
    _ledger.clear()
    wallet.record(agent="content", kind="image", cost_inr=88.0)
    check("INR back-derives a USD figure so both columns are populated",
          _ledger[-1]["cost_usd"] > 0, str(_ledger[-1]))

    _ledger.clear()
    wallet.record_llm_usage(agent="manager", model="nousresearch/hermes-4-405b",
                            usage={"prompt_tokens": 1_000_000, "completion_tokens": 0})
    check("token usage prices off the configured per-million rate",
          abs(_ledger[-1]["cost_usd"] - mcfg.FALLBACK_COST_IN_PER_M) < 1e-6,
          str(_ledger[-1]))

    _ledger.clear()
    wallet.record_llm_usage(agent="manager", model="m",
                            usage={"prompt_tokens": 100, "completion_tokens": 10},
                            reported_cost_usd=0.5)
    check("OpenRouter's own reported cost wins over the estimate",
          abs(_ledger[-1]["cost_usd"] - 0.5) < 1e-9, str(_ledger[-1]))

    _ledger.clear()
    wallet.record_llm_usage(agent="manager", model="m", usage={})
    check("a call with no measurable usage writes no noise row", not _ledger, str(_ledger))

    print(f"\n{'='*58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
