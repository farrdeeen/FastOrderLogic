"""
tests/test_brain_blocks.py
──────────────────────────
FULLY LOCAL checks on the editable prompt-block registry. No DB, no LLM: the
brain_db layer is stubbed, so this runs anywhere.

Covers the two things most likely to break silently:

  1. REENTRANCY. Every writer in core_rules / brain_settings holds a module lock
     across a read-modify-write, and the read half re-takes that lock to publish
     the refreshed cache. With a plain threading.Lock that deadlocks — but ONLY
     on the cache-miss path, which is reached only when another worker has
     changed the brain. It therefore passes every single-process test and hangs
     the Save button in production. The locks must stay RLocks.

  2. DEFAULTS. With no admin overrides the assembled prompt must equal
     _BASE_SYSTEM_PROMPT byte for byte, and no registered block may have empty
     default text (an empty helper-LLM prompt would break intent routing).

Run:  backend$ venv/bin/python tests/test_brain_blocks.py
"""

import sys
import threading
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


# ── Stub brain_db: an in-memory config store with a bumpable version ──────────
_store: dict[str, str] = {}
_version = [0]

stub = types.ModuleType("services.brain_db")
stub.VERSION_KEY = "version"
stub.TRAINING_DOC_KEY = "training_doc"
stub.ensure_schema = lambda: True
stub.is_available = lambda: True
stub.current_version = lambda: _version[0]
stub.bump_version = lambda: (_version.__setitem__(0, _version[0] + 1), _version[0])[1]
stub.get_config = lambda k, d="": _store.get(k, d)


def _set_config(k, v, bump=True):
    _store[k] = v
    if bump:
        stub.bump_version()
    return True


stub.set_config = _set_config
stub.get_json = lambda k, default=None: (__import__("json").loads(_store[k]) if k in _store else default)
stub.set_json = lambda k, v, bump=True: _set_config(k, __import__("json").dumps(v), bump)
sys.modules["services.brain_db"] = stub

from services import brain_settings as bset  # noqa: E402
from services import core_rules as cr  # noqa: E402


def run_write_path(name: str, warm, force_cache_miss, call) -> bool:
    """A writer must finish even when the cached version is stale — the exact
    condition another worker's edit creates."""
    warm()
    stub.bump_version()
    force_cache_miss()
    done = threading.Event()

    def go():
        try:
            call()
        finally:
            done.set()

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return done.wait(8)


def run():
    print("── Lock reentrancy (Save button hangs if this regresses) ──")
    check("locks are reentrant",
          type(cr._lock).__name__ == "RLock" and type(bset._lock).__name__ == "RLock",
          f"core_rules={type(cr._lock).__name__} brain_settings={type(bset._lock).__name__}")

    for label, mod, attr, call in (
        ("core_rules.set_block", cr, "_overrides_version",
         lambda: cr.set_block("dir_payment_nudge", text="probe")),
        ("core_rules.reset_block", cr, "_overrides_version",
         lambda: cr.reset_block("dir_payment_nudge")),
        ("core_rules.add_block", cr, "_overrides_version",
         lambda: cr.add_block("probe", "probe text")),
        ("core_rules.reset_all", cr, "_overrides_version", cr.reset_all),
        ("brain_settings.update_settings", bset, "_cache_version",
         lambda: bset.update_settings({"knowledge_k": 5})),
        ("brain_settings.reset_settings", bset, "_cache_version", bset.reset_settings),
    ):
        warm = cr.get_blocks if mod is cr else bset.get_settings
        ok = run_write_path(label, warm, lambda m=mod, a=attr: setattr(m, a, -999), call)
        check(f"{label} completes with a stale cache", ok, "DEADLOCK")

    print("\n── Defaults ──")
    _store.clear()
    stub.bump_version()
    from services.ai_service import _BASE_SYSTEM_PROMPT
    check("no overrides → prompt is the base prompt verbatim",
          cr.assemble_core_prompt() == _BASE_SYSTEM_PROMPT)

    blocks = cr.get_blocks()
    check("every registered block has default text",
          all((b["text"] or "").strip() for b in blocks),
          str([b["id"] for b in blocks if not (b["text"] or "").strip()]))
    check("helper-LLM prompts are required (cannot be switched off)",
          all(b["required"] for b in blocks if b["kind"] == cr.KIND_MACHINERY))

    cr.set_block("sys_classifier", enabled=False)
    check("switching off a required block is refused",
          cr.get_block("sys_classifier")["enabled"] is True)

    cr.set_block("dir_support_handoff", enabled=False)
    check("a disabled directive yields empty text",
          cr.text_for("dir_support_handoff") == "")
    cr.reset_all()

    print("\n── Prompt composition ──")
    check("directives are NOT joined into the system prompt",
          cr.text_for("dir_dispatch_ack") not in cr.assemble_core_prompt())
    check("language directive substitutes its placeholder",
          "Hindi" in cr.text_for("dir_language", language="Hindi"))
    check("a bad placeholder does not raise",
          isinstance(cr.text_for("dir_language"), str))

    print(f"\n{'='*58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
