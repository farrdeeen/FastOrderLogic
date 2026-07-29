"""
services/brain_store.py
───────────────────────
The sales agent's semantic memory, stored in MySQL. Replaces the embedded
ChromaDB that used to live in `services/vector_store.py`.

Four logical collections (now just a column, not four databases):
  • product_knowledge — one row per catalogue product (name, specs, price, link)
  • faq_policy        — chunked FAQ / shipping / returns / warranty / policy text
  • admin_knowledge   — admin-curated Q→A answers (NEVER wiped by reseed)
  • knowledge_gaps    — customer questions the bot could NOT answer

Why MySQL instead of a vector database
  • Chroma's index lived in each gunicorn worker's own memory and was fed by an
    IN-PROCESS pubsub, so with `--workers 2` an admin edit reached exactly one
    worker until the next restart. No amount of cache invalidation can fix that
    from inside the workers — the index has to leave the process.
  • The whole brain is ~600 vectors. At that size an exact numpy dot product over
    a (600 × 384) matrix takes well under a millisecond — genuinely faster than an
    approximate HNSW lookup, and exact instead of approximate. The index, the
    write-ahead log, the segment cache and the per-process staleness all go away.

How freshness works
  • Every write bumps `brain_db`'s version stamp. Every read compares the cached
    matrix's version against it and reloads on a mismatch. Any worker sees any
    edit within one second, with no restart and no reseed.

Public API is deliberately identical to the old vector_store module (query /
upsert / delete / count / list_entries / get_one / replace_all / stats), so call
sites only changed their import.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from sqlalchemy import bindparam, text

from database import SessionLocal
from services import brain_db

logger = logging.getLogger(__name__)

# ── Config (same env vars as before, so the live server needs no .env change) ──
_EMBEDDER = os.getenv("RAG_EMBEDDER", "fastembed").strip().lower()
_FASTEMBED_MODEL = os.getenv(
    "RAG_EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
# Where FastEmbed keeps its ~120MB ONNX model. RAG_CHROMA_DIR is honoured as a
# legacy fallback purely so the model already downloaded on the live server is
# reused after the Chroma database itself is gone.
_EMBED_CACHE = (
    os.getenv("RAG_EMBED_CACHE")
    or str(Path(os.getenv("RAG_BRAIN_DIR") or os.getenv("RAG_CHROMA_DIR", "data")) / ".fastembed_cache")
)

# Rows per INSERT. A batch carries the document text plus a 1.5KB vector each, so
# a few hundred rows in one statement can exceed MySQL's max_allowed_packet — the
# FAQ collection alone reseeds ~500 chunks at a time.
_WRITE_CHUNK = 100

PRODUCT_KNOWLEDGE = "product_knowledge"
FAQ_POLICY = "faq_policy"
ADMIN_KNOWLEDGE = "admin_knowledge"
KNOWLEDGE_GAPS = "knowledge_gaps"
COLLECTIONS = (PRODUCT_KNOWLEDGE, FAQ_POLICY, ADMIN_KNOWLEDGE, KNOWLEDGE_GAPS)


# ─────────────────────────────────────────────────────────────────────────────
# Embedding
# ─────────────────────────────────────────────────────────────────────────────

_embed_lock = threading.Lock()
_embed_model = None
_embed_failed = False


def _numpy():
    import numpy as np
    return np


def _fastembed():
    """The multilingual FastEmbed model, loaded once per process (first call may
    download it). Raises on failure so the caller can degrade."""
    global _embed_model
    if _embed_model is None:
        with _embed_lock:
            if _embed_model is None:
                from fastembed import TextEmbedding
                try:
                    Path(_EMBED_CACHE).mkdir(parents=True, exist_ok=True)
                except Exception:
                    pass
                _embed_model = TextEmbedding(model_name=_FASTEMBED_MODEL, cache_dir=_EMBED_CACHE)
                logger.info("brain_store: FastEmbed ready model=%s", _FASTEMBED_MODEL)
    return _embed_model


def _embed_openai(texts: list[str]):
    """Optional cloud embedder (RAG_EMBEDDER=openai), kept from the old store."""
    import httpx
    key = os.getenv("OPENAI_API_KEY", "")
    if not key:
        raise RuntimeError("RAG_EMBEDDER=openai but OPENAI_API_KEY is empty")
    model = os.getenv("RAG_EMBED_MODEL", "text-embedding-3-small")
    resp = httpx.post(
        "https://api.openai.com/v1/embeddings",
        json={"model": model, "input": texts},
        headers={"Authorization": f"Bearer {key}"},
        timeout=30,
    )
    resp.raise_for_status()
    rows = sorted(resp.json().get("data") or [], key=lambda d: d.get("index", 0))
    return [r["embedding"] for r in rows]


def embed(texts: list[str]):
    """Embed a batch of strings → an (N × dim) float32 numpy array.

    Returns an empty array (and logs once) if the embedder can't be loaded, so a
    missing model degrades retrieval to keyword search instead of crashing."""
    global _embed_failed
    np = _numpy()
    texts = [t or "" for t in texts]
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    try:
        if _EMBEDDER == "openai":
            vectors = _embed_openai(texts)
        else:
            vectors = list(_fastembed().embed(texts))
        return np.asarray(vectors, dtype=np.float32)
    except Exception as exc:
        if not _embed_failed:
            _embed_failed = True
            logger.warning("brain_store: embedding unavailable (%s) — keyword fallback", exc)
        return np.zeros((0, 0), dtype=np.float32)


def _normalize(matrix):
    """Row-wise L2 normalisation, so cosine similarity is a plain dot product."""
    np = _numpy()
    if matrix.size == 0:
        return matrix
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def embeddings_available() -> bool:
    """Whether semantic search can actually run (model loadable)."""
    if _EMBEDDER == "openai":
        return bool(os.getenv("OPENAI_API_KEY"))
    try:
        _fastembed()
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Row IO
# ─────────────────────────────────────────────────────────────────────────────

def _check(collection: str) -> str:
    if collection not in COLLECTIONS:
        raise ValueError(f"unknown collection: {collection!r}")
    return collection


def _loads(raw) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def is_available() -> bool:
    """True when the brain tables are reachable. (Semantic search additionally
    needs the embedder — see embeddings_available.)"""
    return brain_db.is_available()


# ── Cached per-collection matrix ──────────────────────────────────────────────
# collection → (version, ids, documents, metadatas, normalized matrix)
_cache: dict[str, tuple] = {}
_cache_lock = threading.Lock()


def _load(collection: str) -> tuple:
    """Every row of a collection plus its normalised embedding matrix, reloaded
    only when the brain version has moved on."""
    np = _numpy()
    version = brain_db.current_version()
    hit = _cache.get(collection)
    if hit is not None and hit[0] == version:
        return hit

    ids: list[str] = []
    docs: list[str] = []
    metas: list[dict] = []
    vectors: list = []
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT id, document, meta, embedding, dim FROM brain_entries "
                    "WHERE collection = :c ORDER BY id"
                ),
                {"c": collection},
            ).all()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store: load(%s) failed: %s", collection, exc)
        return hit if hit is not None else (version, [], [], [], np.zeros((0, 0), dtype=np.float32))

    for row in rows:
        ids.append(row[0])
        docs.append(row[1] or "")
        metas.append(_loads(row[2]))
        blob, dim = row[3], int(row[4] or 0)
        vectors.append(
            np.frombuffer(blob, dtype=np.float32) if (blob and dim) else np.zeros(0, dtype=np.float32)
        )

    dims = {v.shape[0] for v in vectors if v.shape[0]}
    if len(dims) == 1:
        width = dims.pop()
        # Rows without an embedding get a zero row: they stay listable/editable but
        # can never win a similarity search.
        matrix = np.vstack([v if v.shape[0] == width else np.zeros(width, dtype=np.float32)
                            for v in vectors]) if vectors else np.zeros((0, 0), dtype=np.float32)
        matrix = _normalize(matrix)
    else:
        if len(dims) > 1:
            logger.warning("brain_store: %s has mixed embedding widths %s — search disabled "
                           "for it until a reseed", collection, sorted(dims))
        matrix = np.zeros((0, 0), dtype=np.float32)

    entry = (version, ids, docs, metas, matrix)
    with _cache_lock:
        _cache[collection] = entry
    return entry


def _matches(meta: dict, where: Optional[dict]) -> bool:
    """Chroma-compatible simple equality filter ({'label': 'store_policy'})."""
    if not where:
        return True
    return all(meta.get(key) == value for key, value in where.items())


_UPSERT_SQL = (
    "INSERT INTO brain_entries (id, collection, document, meta, embedding, dim) "
    "VALUES (:id, :c, :doc, :meta, :emb, :dim) "
    "ON DUPLICATE KEY UPDATE document = VALUES(document), meta = VALUES(meta), "
    "embedding = VALUES(embedding), dim = VALUES(dim)"
)

# Same, but a payload with dim=0 means "text unchanged — keep the stored vector".
_UPSERT_KEEP_VEC_SQL = (
    "INSERT INTO brain_entries (id, collection, document, meta, embedding, dim) "
    "VALUES (:id, :c, :doc, :meta, :emb, :dim) "
    "ON DUPLICATE KEY UPDATE document = VALUES(document), meta = VALUES(meta), "
    "embedding = IF(VALUES(dim) = 0, embedding, VALUES(embedding)), "
    "dim = IF(VALUES(dim) = 0, dim, VALUES(dim))"
)


def _execute_chunked(db, sql: str, params: list[dict]) -> None:
    """Run one INSERT per _WRITE_CHUNK rows, so a large reseed can't blow past
    max_allowed_packet."""
    for start in range(0, len(params), _WRITE_CHUNK):
        db.execute(text(sql), params[start:start + _WRITE_CHUNK])


# ─────────────────────────────────────────────────────────────────────────────
# Public ops
# ─────────────────────────────────────────────────────────────────────────────

def query(collection: str, text_query: str, k: int = 4, where: Optional[dict] = None) -> list[dict]:
    """The `k` closest memories to `text_query`, closest first.

    Returns the same shape the Chroma-backed store returned — {id, document,
    metadata, distance} with distance as cosine distance (0 = identical) — so the
    ranking and thresholds in customer_rag.py are unchanged."""
    _check(collection)
    text_query = (text_query or "").strip()
    if not text_query or not is_available():
        return []
    np = _numpy()
    _version, ids, docs, metas, matrix = _load(collection)
    if not ids or matrix.size == 0:
        return []

    q = embed([text_query])
    if q.size == 0 or q.shape[1] != matrix.shape[1]:
        return []
    q = _normalize(q)[0]

    scores = matrix @ q                       # cosine similarity, rows are unit length
    order = np.argsort(-scores)

    out: list[dict] = []
    for i in order:
        if len(out) >= max(1, k):
            break
        meta = metas[i]
        if not _matches(meta, where):
            continue
        out.append({
            "id": ids[i],
            "document": docs[i],
            "metadata": meta,
            "distance": float(1.0 - scores[i]),
        })
    return out


def upsert(collection: str, ids: list[str], documents: list[str],
           metadatas: Optional[list[dict]] = None) -> int:
    """Insert or replace rows, embedding each document. Bumps the brain version so
    every worker picks the change up on its next message."""
    _check(collection)
    if not ids or not is_available():
        return 0
    documents = list(documents or [])
    metadatas = list(metadatas or [{} for _ in ids])
    vectors = embed(documents)
    has_vectors = vectors.size > 0 and vectors.shape[0] == len(ids)

    params = []
    for i, entry_id in enumerate(ids):
        vec = vectors[i] if has_vectors else None
        params.append({
            "id": entry_id,
            "c": collection,
            "doc": documents[i] if i < len(documents) else "",
            "meta": json.dumps(metadatas[i] if i < len(metadatas) else {}, ensure_ascii=False),
            "emb": vec.astype("float32").tobytes() if vec is not None else None,
            "dim": int(vec.shape[0]) if vec is not None else 0,
        })
    try:
        db = SessionLocal()
        try:
            _execute_chunked(db, _UPSERT_SQL, params)
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.upsert(%s) failed: %s", collection, exc)
        return 0
    brain_db.bump_version()
    return len(ids)


def delete(collection: str, ids: list[str]) -> int:
    _check(collection)
    if not ids or not is_available():
        return 0
    try:
        db = SessionLocal()
        try:
            db.execute(
                text("DELETE FROM brain_entries WHERE collection = :c AND id IN :ids")
                .bindparams(bindparam("ids", expanding=True)),
                {"c": collection, "ids": list(ids)},
            )
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.delete(%s) failed: %s", collection, exc)
        return 0
    brain_db.bump_version()
    return len(ids)


def count(collection: str) -> int:
    _check(collection)
    if not is_available():
        return 0
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT COUNT(*) FROM brain_entries WHERE collection = :c"),
                {"c": collection},
            ).first()
        finally:
            db.close()
        return int(row[0]) if row else 0
    except Exception as exc:
        logger.warning("brain_store.count(%s) failed: %s", collection, exc)
        return 0


def list_entries(collection: str, limit: int = 50, offset: int = 0) -> list[dict]:
    _check(collection)
    if not is_available():
        return []
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT id, document, meta FROM brain_entries WHERE collection = :c "
                    "ORDER BY updated_at DESC, id LIMIT :lim OFFSET :off"
                ),
                {"c": collection, "lim": max(1, limit), "off": max(0, offset)},
            ).all()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.list_entries(%s) failed: %s", collection, exc)
        return []
    return [{"id": r[0], "document": r[1] or "", "metadata": _loads(r[2])} for r in rows]


def get_one(collection: str, doc_id: str) -> Optional[dict]:
    _check(collection)
    if not doc_id or not is_available():
        return None
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT id, document, meta FROM brain_entries "
                     "WHERE collection = :c AND id = :id"),
                {"c": collection, "id": doc_id},
            ).first()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.get_one(%s) failed: %s", collection, exc)
        return None
    if not row:
        return None
    return {"id": row[0], "document": row[1] or "", "metadata": _loads(row[2])}


def replace_all(collection: str, ids: list[str], documents: list[str],
                metadatas: Optional[list[dict]] = None) -> int:
    """Make the collection contain exactly the given ids.

    Only rows whose text actually CHANGED are re-embedded — a reseed that finds
    nothing new now costs one SELECT instead of embedding every chunk again."""
    _check(collection)
    if not is_available():
        return 0
    documents = list(documents or [])
    metadatas = list(metadatas or [{} for _ in ids])

    try:
        db = SessionLocal()
        try:
            existing = {
                r[0]: (r[1] or "", int(r[2] or 0))
                for r in db.execute(
                    text("SELECT id, document, dim FROM brain_entries WHERE collection = :c"),
                    {"c": collection},
                ).all()
            }
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.replace_all(%s) read failed: %s", collection, exc)
        return 0

    changed_idx = [
        i for i, entry_id in enumerate(ids)
        if existing.get(entry_id, ("", 0))[0] != (documents[i] if i < len(documents) else "")
        or existing.get(entry_id, ("", 0))[1] == 0
    ]
    vectors = embed([documents[i] for i in changed_idx]) if changed_idx else None
    has_vectors = vectors is not None and vectors.size > 0 and vectors.shape[0] == len(changed_idx)
    new_vec = {changed_idx[j]: vectors[j] for j in range(len(changed_idx))} if has_vectors else {}

    params = []
    for i, entry_id in enumerate(ids):
        vec = new_vec.get(i)
        row = {
            "id": entry_id,
            "c": collection,
            "doc": documents[i] if i < len(documents) else "",
            "meta": json.dumps(metadatas[i] if i < len(metadatas) else {}, ensure_ascii=False),
        }
        if vec is not None:
            row["emb"] = vec.astype("float32").tobytes()
            row["dim"] = int(vec.shape[0])
        else:
            row["emb"] = None
            row["dim"] = 0
        params.append(row)

    stale = [entry_id for entry_id in existing if entry_id not in set(ids)]
    try:
        db = SessionLocal()
        try:
            if params:
                # Keep the existing embedding when this row's text is unchanged
                # (dim=0 in the payload means "nothing new to store").
                _execute_chunked(db, _UPSERT_KEEP_VEC_SQL, params)
            if stale:
                db.execute(
                    text("DELETE FROM brain_entries WHERE collection = :c AND id IN :ids")
                    .bindparams(bindparam("ids", expanding=True)),
                    {"c": collection, "ids": stale},
                )
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_store.replace_all(%s) write failed: %s", collection, exc)
        return 0

    brain_db.bump_version()
    logger.info("brain_store.replace_all(%s): %d rows (%d re-embedded, %d removed)",
                collection, len(ids), len(changed_idx), len(stale))
    return len(ids)


def stats() -> dict:
    available = is_available()
    return {
        "available": available,
        "embedder": _EMBEDDER,
        "embed_model": _FASTEMBED_MODEL if _EMBEDDER == "fastembed" else os.getenv("RAG_EMBED_MODEL", ""),
        "path": "mysql:brain_entries",
        "version": brain_db.current_version() if available else 0,
        "collections": {name: count(name) for name in COLLECTIONS} if available
                       else {name: 0 for name in COLLECTIONS},
    }
