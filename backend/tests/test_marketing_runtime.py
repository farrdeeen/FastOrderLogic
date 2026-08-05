"""
tests/test_marketing_runtime.py
───────────────────────────────
FULLY LOCAL checks on the autonomy gate and the tool registry. No DB, no LLM:
brain_db and the marketing store are stubbed, so this runs anywhere.

The autonomy gate is the load-bearing safety property of the whole suite. The
dial in the UI is only meaningful because ONE function — tools.dispatch() —
intercepts every outward call, and because no adapter is reachable except
through it. If that interception regresses, an agent set to "needs approval"
starts publishing and spending, and nothing else in the system would notice.

Covers:

  1. THE GATE. With autonomy='approve', an outward tool must not execute — it
     must produce a pending_approval row instead, with the arguments preserved
     so a human can actually review what was asked for. With 'auto' the same
     call goes through.

  2. WHAT THE GATE DOES NOT BLOCK. Read-only tools must keep working at every
     autonomy level, or an agent set to 'approve' can't even gather the facts
     needed to write a good proposal.

  3. OWNERSHIP. A tool belonging to another agent is refused, so the Social
     Media Manager can't launch ad campaigns.

  4. THE BUDGET FLOOR. The Ad Agent may lower a budget but never raise one —
     enforced in Python, not merely asked for in the prompt, so a persuasive
     instruction can't talk it into a rise.

  5. FAILURE SHAPE. A tool that raises reports back to the model instead of
     killing the run, and an oversized result is truncated rather than blowing
     the context window.

Run:  backend$ python3 tests/test_marketing_runtime.py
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

from services.marketing import agents  # noqa: E402
from services.marketing import config as mcfg  # noqa: E402
from services.marketing import store as mstore  # noqa: E402

# ── Stub the store's DB layer: an in-memory work board ────────────────────────
_rows: dict[str, dict] = {}
_seq = [0]


def _fake_create(**kw):
    _seq[0] += 1
    wid = f"w{_seq[0]}"
    _rows[wid] = {"id": wid, **kw}
    return wid


mstore.ensure_schema = lambda: True
mstore.create_work = _fake_create
mstore.get_work = lambda wid: _rows.get(wid)
mstore.list_work = lambda **kw: list(_rows.values())

from services.marketing import tools  # noqa: E402  (registers on import)

OUTWARD = {name: t for name, t in tools.all_tools().items() if t.outward}


def set_autonomy(agent, level):
    _config.clear()
    agents._invalidate()
    agents.update_agent(agent, {"autonomy": level, "enabled": True})


def ctx(agent):
    return tools.ToolContext(agent=agent)


def run():
    print("── The registry ──")
    check("every agent has at least one read-only tool",
          all(any(not t.outward for t in tools.tools_for(a)) for a in mcfg.AGENT_IDS))
    check("every outward tool declares the kind it queues as",
          all(t.creates_kind for t in OUTWARD.values()),
          str([n for n, t in OUTWARD.items() if not t.creates_kind]))
    check("the money-spending tools are all marked outward",
          {"create_creative", "schedule_post", "propose_campaign", "adjust_campaign"}
          <= set(OUTWARD),
          str(sorted(OUTWARD)))
    check("delegate is NOT outward (it only moves work between agents)",
          not tools.get("delegate").outward)

    print("\n── The gate: autonomy='approve' must intercept ──")
    _rows.clear()
    set_autonomy("content", mcfg.AUTONOMY_APPROVE)
    args = {"product": "Mantra MFS100", "format": "video", "angle": "fast"}
    out = tools.dispatch("create_creative", args, ctx("content"))
    check("the model is told it was queued, not that it succeeded",
          "approval" in out.lower() and "nothing has been published" in out.lower(), out)
    queued = [r for r in _rows.values() if r["status"] == mcfg.STATUS_QUEUED]
    pending = [r for r in _rows.values() if r["status"] == mcfg.STATUS_PENDING_APPROVAL]
    check("no executable row was created", not queued, str(queued))
    check("exactly one pending_approval row was", len(pending) == 1, str(pending))
    check("the arguments are preserved for the reviewer",
          pending and pending[0]["payload"]["arguments"] == args,
          str(pending[0]["payload"]) if pending else "")
    check("the row records which tool was blocked",
          pending and pending[0]["payload"]["tool"] == "create_creative")

    print("\n── …and every outward tool is gated, not just that one ──")
    # Minimal args that PASS validation. Empty args no longer reach the gate at
    # all — Tool.validate refuses a call that cannot succeed before it becomes a
    # row a human is asked to approve — so dispatching {} would test the refusal
    # path rather than the gating property this block is about.
    VALID_ARGS = {
        "create_creative": {"product": "Mantra MFS100"},
        "schedule_post": {"platforms": ["facebook"], "caption": "A real caption."},
        "propose_campaign": {"platform": "meta", "objective": "sales",
                             "daily_budget_inr": 500},
        "adjust_campaign": {"campaign_id": "c1", "action": "pause"},
    }
    for name, tool in sorted(OUTWARD.items()):
        agent = tool.agents[0]
        set_autonomy(agent, mcfg.AUTONOMY_APPROVE)
        _rows.clear()
        res = tools.dispatch(name, dict(VALID_ARGS.get(name, {})), ctx(agent))
        check(f"{name} is intercepted", "approval" in res.lower(), res[:90])

    print("\n── autonomy='auto' lets the same call through ──")
    _rows.clear()
    set_autonomy("content", mcfg.AUTONOMY_AUTO)
    out = tools.dispatch("create_creative", args, ctx("content"))
    queued = [r for r in _rows.values() if r["status"] == mcfg.STATUS_QUEUED]
    check("an executable row is created", len(queued) == 1, str(_rows))
    check("the model is told it was queued for generation",
          "queued" in out.lower() and "approval" not in out.lower(), out)

    print("\n── autonomy='off' still fails closed ──")
    _rows.clear()
    set_autonomy("content", mcfg.AUTONOMY_OFF)
    out = tools.dispatch("create_creative", args, ctx("content"))
    check("'off' is treated as needing approval, never as 'auto'",
          "approval" in out.lower(), out)

    print("\n── What the gate must NOT block ──")
    set_autonomy("content", mcfg.AUTONOMY_APPROVE)
    called = []
    probe = tools.Tool(
        name="_probe_read", description="d", parameters={"type": "object", "properties": {}},
        handler=lambda a, c: (called.append(1), "real result")[1],
        agents=mcfg.AGENT_IDS,
    )
    tools.register(probe)
    res = tools.dispatch("_probe_read", {}, ctx("content"))
    check("a read-only tool runs even at 'approve'", called and res == "real result", res)

    print("\n── Ownership ──")
    set_autonomy("social", mcfg.AUTONOMY_AUTO)
    res = tools.dispatch("propose_campaign",
                         {"platform": "meta", "objective": "x", "daily_budget_inr": 10},
                         ctx("social"))
    check("an agent cannot call another agent's tool", "not available" in res.lower(), res)
    res = tools.dispatch("no_such_tool", {}, ctx("social"))
    check("an unknown tool is reported, not raised", "no such tool" in res.lower(), res)

    print("\n── The Ad Agent's budget floor ──")
    _rows.clear()
    set_autonomy("ads", mcfg.AUTONOMY_AUTO)
    cid = _fake_create(kind=mcfg.KIND_CAMPAIGN, agent="ads", title="Meta",
                       status=mcfg.STATUS_QUEUED,
                       payload={"daily_budget_inr": 500.0})
    _rows[cid]["payload"] = {"daily_budget_inr": 500.0}
    res = tools.dispatch("adjust_campaign",
                         {"campaign_id": cid, "action": "set_budget", "daily_budget_inr": 2000},
                         ctx("ads"))
    check("raising a budget is refused in code, not just in the prompt",
          "cannot raise" in res.lower(), res)
    res = tools.dispatch("adjust_campaign",
                         {"campaign_id": cid, "action": "set_budget", "daily_budget_inr": 200},
                         ctx("ads"))
    check("lowering a budget is allowed", "recorded" in res.lower(), res)
    res = tools.dispatch("adjust_campaign",
                         {"campaign_id": "nope", "action": "pause"}, ctx("ads"))
    check("an unknown campaign id is reported", "no campaign found" in res.lower(), res)

    print("\n── Social is fed by the handoff, not by a parallel delegation ──")

    # Observed live on 2026-08-05: given one product task the Top Manager
    # delegated to Content AND to Social in the same run. Social went looking for
    # a creative that was still sitting unapproved, found none, and scheduled a
    # post against the PRODUCT id — a post with no image, queued for a human to
    # approve. The branches ran in parallel and the second could not succeed,
    # because its input did not exist yet.
    import services.marketing.tools.workflow as wf

    _rows.clear()
    set_autonomy("manager", mcfg.AUTONOMY_AUTO)
    set_autonomy("social", mcfg.AUTONOMY_APPROVE)
    set_autonomy("content", mcfg.AUTONOMY_APPROVE)

    real_ready = wf._ready_to_post_creative
    wf._ready_to_post_creative = lambda: None
    refused = tools.dispatch(
        "delegate", {"agent": "social", "instruction": "Post the new creative."},
        ctx("manager"),
    )
    check("delegating to Social with no finished creative is refused",
          "no finished creative" in refused.lower(), refused[:100])
    check("…and no task row was created for it",
          not [r for r in _rows.values() if r.get("agent") == "social"], str(_rows))
    check("…the Manager is pointed at Content instead",
          "Content Creator" in refused)
    check("…and told the posting step is automatic",
          "automatically" in refused)

    # Content is never blocked — it is the branch that has to run first.
    _rows.clear()
    ok = tools.dispatch(
        "delegate", {"agent": "content", "instruction": "Make a creative for X."},
        ctx("manager"),
    )
    check("delegating to the Content Creator still works",
          "Delegated to" in ok, ok[:100])

    # Once a creative is actually ready, Social is a legitimate target again —
    # an admin may want a second post of an existing asset.
    _rows.clear()
    wf._ready_to_post_creative = lambda: {"id": "c1"}
    allowed = tools.dispatch(
        "delegate", {"agent": "social", "instruction": "Post creative c1."},
        ctx("manager"),
    )
    check("…and Social is allowed once a finished creative exists",
          "Delegated to" in allowed, allowed[:100])
    wf._ready_to_post_creative = real_ready

    print("\n── Failure shape ──")
    boom = tools.Tool(
        name="_probe_boom", description="d", parameters={"type": "object", "properties": {}},
        handler=lambda a, c: (_ for _ in ()).throw(ValueError("kaboom")),
        agents=mcfg.AGENT_IDS,
    )
    tools.register(boom)
    res = tools.dispatch("_probe_boom", {}, ctx("manager"))
    check("a raising tool reports back instead of killing the run",
          "kaboom" in res and res.startswith("Tool '_probe_boom' failed"), res)

    big = tools.Tool(
        name="_probe_big", description="d", parameters={"type": "object", "properties": {}},
        handler=lambda a, c: "x" * (mcfg.MAX_TOOL_RESULT_CHARS + 5000),
        agents=mcfg.AGENT_IDS,
    )
    tools.register(big)
    res = tools.dispatch("_probe_big", {}, ctx("manager"))
    check("an oversized result is truncated, not passed through",
          len(res) < mcfg.MAX_TOOL_RESULT_CHARS + 200 and "truncated" in res,
          f"len={len(res)}")

    print("\n── Agent config safety ──")
    _config.clear()
    agents._invalidate()
    agents.update_agent("ads", {"autonomy": "auto"})
    agents.update_agent("ads", {"autonomy": "definitely-not-a-level"})
    check("an invalid autonomy never lands as 'auto'",
          agents.autonomy_for("ads") != mcfg.AUTONOMY_AUTO, agents.autonomy_for("ads"))
    check("requires_approval() defaults true for anything but 'auto'",
          agents.requires_approval("ads"))
    check("a model change is visible without a restart",
          (agents.update_agent("ads", {"model": "x/y-z"}),
           agents.model_for("ads") == "x/y-z")[1])

    print(f"\n{'='*58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
