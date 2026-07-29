#!/usr/bin/env python3
"""
scripts/migrate_chroma_to_mysql.py
──────────────────────────────────
One-shot migration: ChromaDB + the on-disk JSON/text files → the two MySQL tables
that now hold Aria's whole brain (see services/brain_db.py).

What moves
  • the four Chroma collections → `brain_entries`, embeddings included, so nothing
    has to be re-embedded and semantic search behaves identically from message one
  • core_rules.json      → brain_config['core_rules']
  • brain_settings.json  → brain_config['brain_settings']
  • training_doc.txt     → brain_config['training_doc']

Safety
  • READ-ONLY with respect to Chroma — it never writes to or deletes the Chroma
    data. Removing that is a separate, deliberate step (see --print-cleanup).
  • Idempotent: re-running overwrites the same rows with the same values.
  • --dry-run reports exactly what it would write and touches nothing.
  • Refuses to clobber existing MySQL rows unless --force is given, so an accidental
    second run after the admin has started editing can't roll their work back.

Usage (on the VM, in the backend venv, from the backend directory):
    venv/bin/python3 scripts/migrate_chroma_to_mysql.py --dry-run
    venv/bin/python3 scripts/migrate_chroma_to_mysql.py
    venv/bin/python3 scripts/migrate_chroma_to_mysql.py --print-cleanup
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Run from anywhere: put the backend directory on the path.
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# Load backend/.env BEFORE reading any path from the environment. Without this the
# script silently falls back to the repo-local "data/chroma" — which on the live
# server is a stale leftover directory, not the real store at RAG_CHROMA_DIR.
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=BACKEND_DIR / ".env")
except Exception as exc:  # pragma: no cover - dotenv is a hard dependency here
    print(f"WARNING: could not load {BACKEND_DIR / '.env'}: {exc}", file=sys.stderr)

CHROMA_DIR = Path(os.getenv("RAG_CHROMA_DIR", "data/chroma")).expanduser()
if not (CHROMA_DIR / "chroma.sqlite3").exists():
    raise SystemExit(
        f"No chroma.sqlite3 under {CHROMA_DIR}. Set RAG_CHROMA_DIR to the real store "
        "before running — migrating the wrong directory would silently import an "
        "empty or stale brain."
    )
COLLECTIONS = ("product_knowledge", "faq_policy", "admin_knowledge", "knowledge_gaps")


def _log(msg: str) -> None:
    print(msg, flush=True)


# ── Read side: Chroma ─────────────────────────────────────────────────────────

def read_chroma() -> dict[str, list[dict]]:
    """Every row of every collection, embeddings included.

    Uses Chroma's own client (not raw SQLite) so the write-ahead log is replayed
    on open — otherwise the most recent edits, which never reached the persisted
    index, would be silently left behind. That is the very bug being migrated
    away from, and it must not follow the data across."""
    import chromadb
    from chromadb.config import Settings

    client = chromadb.PersistentClient(
        path=str(CHROMA_DIR),
        settings=Settings(anonymized_telemetry=False),
    )
    out: dict[str, list[dict]] = {}
    for name in COLLECTIONS:
        try:
            coll = client.get_collection(name)
        except Exception as exc:
            _log(f"  ! collection {name} not found ({exc}) — skipping")
            out[name] = []
            continue
        res = coll.get(include=["documents", "metadatas", "embeddings"])
        ids = res.get("ids") or []
        docs = res.get("documents") or []
        metas = res.get("metadatas") or []
        embs = res.get("embeddings")
        embs = [] if embs is None else list(embs)
        rows = []
        for i, entry_id in enumerate(ids):
            emb = embs[i] if i < len(embs) else None
            rows.append({
                "id": entry_id,
                "document": (docs[i] if i < len(docs) else "") or "",
                "metadata": (metas[i] if i < len(metas) else {}) or {},
                "embedding": list(emb) if emb is not None and len(emb) else None,
            })
        out[name] = rows
        with_vec = sum(1 for r in rows if r["embedding"])
        _log(f"  {name:20s} {len(rows):5d} rows ({with_vec} with embeddings)")
    return out


def read_files() -> dict[str, str]:
    """The three on-disk stores, as raw strings ready for brain_config."""
    found: dict[str, str] = {}

    core_path = Path(os.getenv("RAG_CORE_RULES_PATH") or (CHROMA_DIR / "core_rules.json"))
    settings_path = Path(os.getenv("RAG_BRAIN_SETTINGS_PATH") or (CHROMA_DIR / "brain_settings.json"))
    doc_path = Path(os.getenv("TRAINING_DOC_PATH", "data/training_doc.txt"))

    for key, path, is_json in (
        ("core_rules", core_path, True),
        ("brain_settings", settings_path, True),
        ("training_doc", doc_path, False),
    ):
        if not path.exists():
            _log(f"  {key:16s} (no file at {path}) — nothing to migrate")
            continue
        raw = path.read_text(encoding="utf-8", errors="ignore")
        if is_json:
            try:
                parsed = json.loads(raw or "{}")
            except Exception as exc:
                _log(f"  ! {key} at {path} is not valid JSON ({exc}) — SKIPPED")
                continue
            if not parsed:
                _log(f"  {key:16s} (empty) — nothing to migrate")
                continue
            found[key] = json.dumps(parsed, ensure_ascii=False)
            _log(f"  {key:16s} {len(parsed)} entr(ies) from {path}")
        else:
            if not raw.strip():
                _log(f"  {key:16s} (empty) — nothing to migrate")
                continue
            found[key] = raw
            _log(f"  {key:16s} {len(raw)} chars from {path}")
    return found


# ── Write side: MySQL ─────────────────────────────────────────────────────────

def write_mysql(entries: dict[str, list[dict]], config: dict[str, str], force: bool) -> None:
    import numpy as np
    from sqlalchemy import text

    from database import SessionLocal
    from services import brain_db
    from services import brain_store as bs

    if not brain_db.ensure_schema():
        raise SystemExit("Could not create/reach the brain tables — aborting.")

    db = SessionLocal()
    try:
        existing = {
            r[0]: int(r[1])
            for r in db.execute(
                text("SELECT collection, COUNT(*) FROM brain_entries GROUP BY collection")
            ).all()
        }

        total = 0
        for collection, rows in entries.items():
            if not rows:
                continue
            # Per-collection, not all-or-nothing: on restart the app re-seeds
            # products and FAQ from their live sources by itself, and those rows
            # are fresher than Chroma's. The curated collections (team answers,
            # gaps) have no such source and must come across. Skipping a populated
            # collection also avoids merging two id sets and leaving stale chunks
            # behind, which a blind upsert would do.
            if existing.get(collection) and not force:
                _log(f"  - {collection} already has {existing[collection]} rows — "
                     f"SKIPPED (--force to replace)")
                continue
            params = []
            for r in rows:
                vec = r["embedding"]
                arr = np.asarray(vec, dtype=np.float32) if vec else None
                params.append({
                    "id": r["id"],
                    "c": collection,
                    "doc": r["document"],
                    "meta": json.dumps(r["metadata"], ensure_ascii=False),
                    "emb": arr.tobytes() if arr is not None else None,
                    "dim": int(arr.shape[0]) if arr is not None else 0,
                })
            # Chunked: a single statement carrying 500 documents plus their vectors
            # can exceed max_allowed_packet.
            bs._execute_chunked(db, bs._UPSERT_SQL, params)
            total += len(params)
            _log(f"  wrote {len(params):5d} rows → brain_entries[{collection}]")

        for key, value in config.items():
            row = db.execute(text("SELECT v FROM brain_config WHERE k = :k"), {"k": key}).first()
            if row and (row[0] or "").strip() and not force:
                _log(f"  ! brain_config[{key}] already set — kept (use --force to replace)")
                continue
            db.execute(
                text("INSERT INTO brain_config (k, v) VALUES (:k, :v) "
                     "ON DUPLICATE KEY UPDATE v = VALUES(v)"),
                {"k": key, "v": value},
            )
            _log(f"  wrote brain_config[{key}]")

        db.commit()
    finally:
        db.close()

    version = brain_db.bump_version()
    _log(f"\n  {total} memories migrated. Brain version is now {version}.")


def verify() -> None:
    """Prove the migrated brain actually answers: counts per collection, plus one
    real semantic query per populated collection."""
    from services import brain_store as bs

    _log("\nVerification")
    s = bs.stats()
    _log(f"  available={s['available']} embedder={s['embedder']} version={s['version']}")
    for name, n in (s.get("collections") or {}).items():
        _log(f"  {name:20s} {n:5d} rows")

    if not bs.embeddings_available():
        _log("  ! embedder not loadable here — skipping live query check")
        return
    for name in COLLECTIONS:
        if not bs.count(name):
            continue
        hits = bs.query(name, "warranty and delivery", k=2)
        if hits:
            top = hits[0]
            _log(f"  {name:20s} query OK — closest {top['distance']:.3f}: "
                 f"{(top['document'] or '')[:70]!r}")
        else:
            _log(f"  ! {name} returned no hits for the probe query")


CLEANUP = """
# ── Removing ChromaDB, once the migration is verified ─────────────────────────
# 1. Confirm the brain answers from MySQL (the dashboard Brain Map shows the same
#    counts, and a trace returns the expected memories).
# 2. Take a copy you can roll back to, then delete ONLY the Chroma artefacts —
#    the same directory also holds kb_docs/ (uploaded source documents) and
#    .fastembed_cache/ (the 120MB embedding model). Both must stay.
#
#    cd "$RAG_CHROMA_DIR"
#    tar czf ~/chroma-backup-$(date +%F).tar.gz chroma.sqlite3 */
#    rm -f chroma.sqlite3
#    find . -maxdepth 1 -type d -regextype posix-extended \\
#         -regex '.*/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' -exec rm -rf {} +
#
# 3. Drop the package:  venv/bin/pip uninstall -y chromadb
# 4. Restart:           sudo systemctl restart fastorderlogic-backend
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="report what would move; write nothing")
    ap.add_argument("--force", action="store_true", help="overwrite rows that already exist in MySQL")
    ap.add_argument("--verify-only", action="store_true", help="skip migration, just check the MySQL brain")
    ap.add_argument("--print-cleanup", action="store_true", help="print the Chroma removal steps and exit")
    args = ap.parse_args()

    if args.print_cleanup:
        print(CLEANUP)
        return

    if args.verify_only:
        verify()
        return

    _log(f"Reading Chroma from {CHROMA_DIR}")
    entries = read_chroma()
    _log("\nReading file-backed stores")
    config = read_files()

    if args.dry_run:
        total = sum(len(v) for v in entries.values())
        _log(f"\nDRY RUN — would write {total} memories and "
             f"{len(config)} config row(s). Nothing was changed.")
        return

    _log("\nWriting to MySQL")
    write_mysql(entries, config, force=args.force)
    verify()
    _log("\nDone. Chroma was NOT touched — run with --print-cleanup for the removal steps.")


if __name__ == "__main__":
    main()
