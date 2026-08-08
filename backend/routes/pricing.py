"""
routes/pricing.py
─────────────────
The store's whole price book, both halves of it:

  • Wholesale — the reference staff quote from when a wholesale buyer asks for a
    price. One row per (product, MOQ) slab in `wholesale_price`: at that minimum
    order quantity the sellable band is min_price … max_price.
  • Retail — what the storefront actually charges. That number is not ours; it
    lives in the store's own `product_colors.price`, one row per colour variant
    of a device, with `original_price` as the MRP beside it.

They sit in one router because they answer one question ("what does this device
cost?") and the dashboard now asks it from a single Pricing tab. Reading either
is open to every dashboard user. Writing is gated server-side, separately for
each half, because hiding a button is not access control:

  wholesale-pricing:edit  → the reference book staff quote from
  retail-pricing:edit     → the live price customers are charged at checkout

GET    /pricing/products          — products + retail variants + slabs (paged)
GET    /pricing/version           — current price-book version (cheap poll)
WS     /pricing/ws                — "prices changed" bell
POST   /pricing/entries           — add a wholesale slab      (wholesale edit)
PUT    /pricing/entries/{id}      — update a wholesale slab   (wholesale edit)
DELETE /pricing/entries/{id}      — remove a wholesale slab   (wholesale edit)
PUT    /pricing/retail            — set retail prices on one product (retail edit)

Registered under both /pricing and the older /wholesale-pricing (see main.py), so
a dashboard tab left open across the deploy keeps working.

Editing a live retail price
───────────────────────────
`product_colors` belongs to the storefront, not to this app: an UPDATE here is
visible to customers on the next page load, and the table carries no audit
column we may add to. So every retail change is journalled into our own
`retail_price_audit` — the before value, the after value, and who typed it. That
row is the only record that the price was ever different, and it is what the
"Updated" column reads from.

Effective retail price mirrors the storefront's own rule (see
meta_datafeed_service._fetch_store_prices): `price` when it is above zero,
otherwise `original_price`. A zero `price` is therefore "no offer price", not
"free", and the dashboard must not present it as a price of ₹0.

Staying live
────────────
A staffer quoting a stale price is a real loss, so a price edit must reach every
open dashboard, not just the editor's. The backend runs several gunicorn workers,
each with its own memory — the trap already documented for the brain (chromadb was
removed for exactly this reason) — so an in-process broadcast alone would only
reach the clients that happen to share a worker with the writer.

The fix is a single monotonic version counter in MySQL, which every worker can see:

  1. every write bumps `wholesale_price_meta.version` in the same transaction;
  2. the writing worker broadcasts to its own websocket clients immediately (0 ms);
  3. a watcher task on every *other* worker probes that counter and broadcasts to
     its clients as soon as it moves (see WATCH_INTERVAL_SECONDS);
  4. clients that cannot hold a websocket fall back to polling /version.

One counter covers both halves of the book: a retail edit bumps the same number a
wholesale edit does. The bell carries no prices — only a version number — so the
unauthenticated socket (same as the orders hub) leaks nothing, and clients refetch
whichever half they are showing through the authenticated REST endpoint.

Our own tables self-provision on first use (same pattern as services/reels/store.py),
so a fresh deploy needs no manual migration step. `product_colors` is never
provisioned or altered here — it is the store's table, and we only read and
UPDATE the two price columns.
"""

import asyncio
import logging
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import bindparam, text

from database import SessionLocal
from auth.clerk_auth import get_current_user as require_user, require_feature

logger = logging.getLogger(__name__)

# Every dashboard user may read the price book; only super admins (or an admin
# explicitly granted the feature via `fol_features`) may change a price. Retail
# is a separate grant from wholesale: one moves a quote, the other moves what a
# customer is charged at checkout.
require_pricing_edit = require_feature("wholesale-pricing:edit")
require_retail_edit = require_feature("retail-pricing:edit")

# No prefix here — main.py mounts this router twice, at /pricing and at the
# legacy /wholesale-pricing.
router = APIRouter(tags=["Pricing"])

_PROVISIONED = False

_DDL = [
    """
    CREATE TABLE IF NOT EXISTS wholesale_price (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        product_id  INT NOT NULL,
        sku_id      VARCHAR(100) NULL,
        moq         INT NOT NULL DEFAULT 1,
        min_price   DECIMAL(12,2) NOT NULL DEFAULT 0,
        max_price   DECIMAL(12,2) NOT NULL DEFAULT 0,
        updated_by  VARCHAR(64) NULL,
        created_at  DATETIME NOT NULL,
        updated_at  DATETIME NOT NULL,
        UNIQUE KEY uq_wholesale_product_moq (product_id, moq),
        INDEX idx_wholesale_sku (sku_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # One row (id=1) holding a monotonic counter — the cross-worker change signal.
    # Named for wholesale because that is what it first served; it now stamps
    # every price change, retail included.
    """
    CREATE TABLE IF NOT EXISTS wholesale_price_meta (
        id          INT PRIMARY KEY,
        version     BIGINT NOT NULL DEFAULT 0,
        updated_at  DATETIME NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # Retail lives in the storefront's product_colors, which has no audit column
    # and is not ours to alter. This is the journal: what the price was, what it
    # became, and who changed it.
    """
    CREATE TABLE IF NOT EXISTS retail_price_audit (
        id          BIGINT AUTO_INCREMENT PRIMARY KEY,
        product_id  INT NOT NULL,
        color_id    INT NOT NULL,
        old_price   DECIMAL(12,2) NULL,
        new_price   DECIMAL(12,2) NOT NULL,
        updated_by  VARCHAR(64) NULL,
        created_at  DATETIME NOT NULL,
        INDEX idx_retail_audit_color (color_id, id),
        INDEX idx_retail_audit_product (product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]

_MAX_PRICE = Decimal("9999999999.99")

# Wire constant, not a description: the event now covers retail too, but a
# dashboard left open across a deploy is listening for this exact string.
CHANGE_EVENT = "wholesale_price_changed"

# One save may reprice every colour of a device; nothing legitimate reprices a
# hundred at once, so a payload that large is a bug or a script.
MAX_RETAIL_ITEMS = 50

# How often a worker with live clients re-reads the version counter to notice a
# price edit made on a *different* worker. One trivial primary-key read.
WATCH_INTERVAL_SECONDS = max(
    0.2, float(os.getenv("WHOLESALE_PRICE_WATCH_SECONDS", "1") or 1)
)


def _now():
    return datetime.utcnow()


def _ensure_table(db) -> None:
    """Create our own tables + seed the meta row. Idempotent + cheap (once/process).

    `product_colors` is not in here on purpose: it is the storefront's table.
    """
    global _PROVISIONED
    if _PROVISIONED:
        return
    try:
        for ddl in _DDL:
            db.execute(text(ddl))
        db.execute(
            text(
                "INSERT INTO wholesale_price_meta (id, version, updated_at) "
                "SELECT 1, 0, :now FROM DUAL "
                "WHERE NOT EXISTS (SELECT 1 FROM wholesale_price_meta WHERE id = 1)"
            ),
            {"now": _now()},
        )
        db.commit()
        _PROVISIONED = True
    except Exception as exc:  # pragma: no cover - provisioning is best-effort
        db.rollback()
        logger.warning("pricing: table provisioning failed: %s", exc)


# ─── Version stamp ────────────────────────────────────────────────────────────
def _read_version(db) -> int:
    row = db.execute(text("SELECT version FROM wholesale_price_meta WHERE id = 1")).scalar()
    return int(row or 0)


def _bump_version(db) -> int:
    """Advance the counter. Call inside the write's transaction, before commit."""
    db.execute(
        text(
            "UPDATE wholesale_price_meta SET version = version + 1, updated_at = :now "
            "WHERE id = 1"
        ),
        {"now": _now()},
    )
    return _read_version(db)


# ─── Live change bell ─────────────────────────────────────────────────────────
class PriceChangeHub:
    """Websocket fan-out for this worker's clients (mirrors OrderChangeHub)."""

    def __init__(self):
        self.clients: Set[WebSocket] = set()
        self.loop = None
        # Highest version this worker has already announced — keeps the watcher
        # from re-broadcasting a change its own request path just pushed.
        self.last_seen: int = 0

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        self.clients.add(websocket)
        await websocket.send_json(
            {"type": "wholesale_price_connected", "version": self.last_seen}
        )

    def disconnect(self, websocket: WebSocket):
        self.clients.discard(websocket)

    async def broadcast(self, payload: dict):
        dead = []
        for websocket in list(self.clients):
            try:
                await websocket.send_json(payload)
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)


price_change_hub = PriceChangeHub()


def notify_price_change(version: int) -> None:
    """Push to this worker's clients right away. Other workers pick it up from
    the version counter via _watch_versions()."""
    if version > price_change_hub.last_seen:
        price_change_hub.last_seen = version
    if not price_change_hub.clients:
        return
    payload = {
        "type": CHANGE_EVENT,
        "version": version,
        "updated_at": _now().isoformat(),
    }
    loop = price_change_hub.loop
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(price_change_hub.broadcast(payload), loop)


async def _watch_versions() -> None:
    """Notice edits made on other workers and ring this worker's clients.

    Only probes while someone is actually connected, so idle workers cost nothing.
    """
    while True:
        try:
            await asyncio.sleep(WATCH_INTERVAL_SECONDS)
            if not price_change_hub.clients:
                continue
            db = SessionLocal()
            try:
                version = _read_version(db)
            finally:
                db.close()
            if version > price_change_hub.last_seen:
                price_change_hub.last_seen = version
                await price_change_hub.broadcast(
                    {
                        "type": CHANGE_EVENT,
                        "version": version,
                        "updated_at": _now().isoformat(),
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - watcher must never die
            logger.warning("pricing: version watcher error: %s", exc)


_WATCHER: Optional[asyncio.Task] = None


def start_price_change_watcher() -> None:
    """Called once per worker from the app startup hook."""
    global _WATCHER
    if _WATCHER and not _WATCHER.done():
        return
    try:
        _WATCHER = asyncio.get_event_loop().create_task(_watch_versions())
    except Exception as exc:  # pragma: no cover
        logger.warning("pricing: could not start version watcher: %s", exc)


@router.websocket("/ws")
async def wholesale_price_ws(websocket: WebSocket):
    """A bell, not a data feed — carries only a version number, so it needs no
    auth and leaks no prices. Clients refetch over the authenticated REST API."""
    await price_change_hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        price_change_hub.disconnect(websocket)
    except Exception:
        price_change_hub.disconnect(websocket)


@router.get("/version")
def price_version(_=Depends(require_user)):
    """Fallback for clients whose websocket cannot connect (proxy, captive wifi)."""
    db = SessionLocal()
    try:
        _ensure_table(db)
        return {"version": _read_version(db)}
    finally:
        db.close()


def _money(value) -> float:
    return float(value or 0)


def _iso(value) -> Optional[str]:
    """DATETIME → ISO string, tolerating drivers that hand back a plain string."""
    if not value:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


# ─── Retail (the storefront's own product_colors) ─────────────────────────────
# Only these columns are touched. The store owns the table; we read four fields
# and UPDATE exactly one.
_RETAIL_SELECT = """
    SELECT color_id, product_id, name, price, original_price
    FROM product_colors
    WHERE product_id IN :ids
    ORDER BY product_id ASC, color_id ASC
"""

# The storefront's own rule for what a customer is quoted, copied from
# meta_datafeed_service._fetch_store_prices: the offer price when set, MRP
# otherwise. Kept here so the dashboard shows the number the customer sees.
_EFFECTIVE_PRICE_SQL = "COALESCE(NULLIF(pcx.price, 0), NULLIF(pcx.original_price, 0))"


def _effective(price: float, mrp: float) -> float:
    return price if price > 0 else (mrp if mrp > 0 else 0.0)


def _variant_payload(row, audit=None) -> dict:
    """One colour variant of a device, plus who last repriced it (if we know)."""
    price = _money(row["price"])
    mrp = _money(row["original_price"])
    # "DEFAULT" is the store's placeholder for a product with no real colour
    # choice — showing it as a variant name would be noise on most products.
    name = (row["name"] or "").strip()
    if name.upper() == "DEFAULT":
        name = ""
    return {
        "color_id": row["color_id"],
        "product_id": row["product_id"],
        "color": name,
        "price": price,
        "mrp": mrp,
        "effective_price": _effective(price, mrp),
        "updated_by": (audit or {}).get("updated_by"),
        "updated_at": _iso((audit or {}).get("created_at")),
    }


def _fetch_retail(db, product_ids: List[int]) -> dict:
    """product_id → [variant, …] for the products on this page."""
    if not product_ids:
        return {}
    rows = db.execute(
        text(_RETAIL_SELECT).bindparams(bindparam("ids", expanding=True)),
        {"ids": product_ids},
    ).mappings().all()
    if not rows:
        return {}

    # Last journalled change per colour — one row each, newest id wins.
    audits: dict = {}
    color_ids = [r["color_id"] for r in rows]
    try:
        for a in db.execute(
            text(
                """
                SELECT a.color_id, a.updated_by, a.created_at
                FROM retail_price_audit a
                JOIN (
                    SELECT color_id, MAX(id) AS id
                    FROM retail_price_audit
                    WHERE color_id IN :cids
                    GROUP BY color_id
                ) last ON last.id = a.id
                """
            ).bindparams(bindparam("cids", expanding=True)),
            {"cids": color_ids},
        ).mappings().all():
            audits[a["color_id"]] = a
    except Exception as exc:  # pragma: no cover - a missing journal must not
        # hide prices; the column it feeds is decoration.
        logger.warning("pricing: retail audit lookup failed: %s", exc)

    by_product: dict = {}
    for row in rows:
        by_product.setdefault(row["product_id"], []).append(
            _variant_payload(row, audits.get(row["color_id"]))
        )
    return by_product


class RetailItem(BaseModel):
    color_id: int
    price: float


class RetailBody(BaseModel):
    product_id: int
    items: List[RetailItem]


class EntryBody(BaseModel):
    product_id: int
    sku_id: Optional[str] = None
    moq: int = 1
    min_price: float = 0
    max_price: float = 0


class EntryPatch(BaseModel):
    moq: Optional[int] = None
    min_price: Optional[float] = None
    max_price: Optional[float] = None


def _validate(moq: int, min_price, max_price) -> tuple:
    """Normalise + reject the combinations that would mislead a quoting staffer."""
    try:
        moq = int(moq)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="MOQ must be a whole number")
    if moq < 1:
        raise HTTPException(status_code=400, detail="MOQ must be at least 1")

    try:
        lo = Decimal(str(min_price)).quantize(Decimal("0.01"))
        hi = Decimal(str(max_price)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Prices must be numbers")

    if lo < 0 or hi < 0:
        raise HTTPException(status_code=400, detail="Prices cannot be negative")
    if lo > _MAX_PRICE or hi > _MAX_PRICE:
        raise HTTPException(status_code=400, detail="Price is out of range")
    if hi < lo:
        raise HTTPException(
            status_code=400, detail="Max price must be greater than or equal to min price"
        )
    # Bound as strings: DECIMAL takes them verbatim, and no DBAPI has to be
    # taught how to adapt a Decimal.
    return moq, str(lo), str(hi)


@router.get("/products")
def list_products(
    q: str = "",
    status: str = "all",          # all | priced | unpriced | no_retail
    limit: int = 50,
    offset: int = 0,
    _=Depends(require_user),
):
    """Paged product list: each product's retail variants and wholesale slabs.

    Searchable by name/SKU. Hidden products stay out of the list unless they
    already carry a wholesale price — an existing price must never silently
    disappear from the book.
    """
    db = SessionLocal()
    try:
        _ensure_table(db)

        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        term = (q or "").strip().lower()
        status = (status or "all").strip().lower()

        where = [
            "(COALESCE(p.is_visible, 1) = 1 "
            " OR EXISTS (SELECT 1 FROM wholesale_price w WHERE w.product_id = p.product_id))"
        ]
        params = {"limit": limit, "offset": offset}

        if term:
            where.append("(LOWER(p.name) LIKE :like OR LOWER(COALESCE(p.sku_id,'')) LIKE :like)")
            params["like"] = f"%{term}%"

        if status == "priced":
            where.append(
                "EXISTS (SELECT 1 FROM wholesale_price w2 WHERE w2.product_id = p.product_id)"
            )
        elif status == "unpriced":
            where.append(
                "NOT EXISTS (SELECT 1 FROM wholesale_price w2 WHERE w2.product_id = p.product_id)"
            )
        elif status == "no_retail":
            # Nothing a customer could be charged: no colour with an offer price
            # and none with an MRP to fall back on.
            where.append(
                "NOT EXISTS (SELECT 1 FROM product_colors pcx "
                f"WHERE pcx.product_id = p.product_id AND {_EFFECTIVE_PRICE_SQL} > 0)"
            )

        where_sql = " AND ".join(where)

        total = db.execute(
            text(f"SELECT COUNT(*) FROM products p WHERE {where_sql}"), params
        ).scalar() or 0

        rows = db.execute(
            text(
                f"""
                SELECT p.product_id, p.name, p.sku_id
                FROM products p
                WHERE {where_sql}
                ORDER BY COALESCE(p.preference, 0) DESC, p.name ASC
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        ).mappings().all()

        items = [
            {
                "product_id": r["product_id"],
                "name": r["name"],
                "sku_id": r["sku_id"] or "",
                "retail": [],
                "slabs": [],
            }
            for r in rows
        ]

        ids = [item["product_id"] for item in items]
        if ids:
            by_product = {item["product_id"]: item for item in items}

            for product_id, variants in _fetch_retail(db, ids).items():
                target = by_product.get(product_id)
                if target:
                    target["retail"] = variants

            slabs = db.execute(
                text(
                    """
                    SELECT id, product_id, sku_id, moq, min_price, max_price,
                           updated_by, updated_at
                    FROM wholesale_price
                    WHERE product_id IN :ids
                    ORDER BY moq ASC
                    """
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": ids},
            ).mappings().all()
            for s in slabs:
                target = by_product.get(s["product_id"])
                if not target:
                    continue
                target["slabs"].append(
                    {
                        "id": s["id"],
                        "moq": s["moq"],
                        "sku_id": s["sku_id"] or "",
                        "min_price": _money(s["min_price"]),
                        "max_price": _money(s["max_price"]),
                        "updated_by": s["updated_by"],
                        "updated_at": _iso(s["updated_at"]),
                    }
                )

        return {
            "total": int(total),
            "limit": limit,
            "offset": offset,
            # Lets the client tell "my data is current" from "I missed an edit"
            # without a second round trip.
            "version": _read_version(db),
            "items": items,
        }
    finally:
        db.close()


def _product_or_404(db, product_id: int):
    row = db.execute(
        text("SELECT product_id, name, sku_id FROM products WHERE product_id = :pid"),
        {"pid": product_id},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return row


def _slab_payload(row):
    return {
        "id": row["id"],
        "product_id": row["product_id"],
        "sku_id": row["sku_id"] or "",
        "moq": row["moq"],
        "min_price": _money(row["min_price"]),
        "max_price": _money(row["max_price"]),
        "updated_by": row["updated_by"],
        "updated_at": _iso(row["updated_at"]),
    }


def _fetch_slab(db, entry_id: int):
    return db.execute(
        text(
            """
            SELECT id, product_id, sku_id, moq, min_price, max_price, updated_by, updated_at
            FROM wholesale_price WHERE id = :id
            """
        ),
        {"id": entry_id},
    ).mappings().first()


def _validate_retail(price) -> str:
    """A retail price is what a customer is charged — reject anything a
    storefront could not honestly display. Zero is allowed and means "no offer
    price": the MRP is quoted instead."""
    try:
        amount = Decimal(str(price)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Retail price must be a number")
    if amount < 0:
        raise HTTPException(status_code=400, detail="Retail price cannot be negative")
    if amount > _MAX_PRICE:
        raise HTTPException(status_code=400, detail="Retail price is out of range")
    # A string keeps DECIMAL exact and spares the driver a Decimal adapter.
    return str(amount)


@router.put("/retail")
def update_retail(body: RetailBody, user=Depends(require_retail_edit)):
    """Set the storefront price on one or more colour variants of a device.

    One transaction for the whole product: repricing three colours must not be
    able to land as two. Every changed row is journalled with its previous value
    — `product_colors` keeps no history of its own.
    """
    if not body.items:
        raise HTTPException(status_code=400, detail="No prices to update")
    if len(body.items) > MAX_RETAIL_ITEMS:
        raise HTTPException(
            status_code=400, detail=f"Too many variants in one save (max {MAX_RETAIL_ITEMS})"
        )

    db = SessionLocal()
    try:
        _ensure_table(db)
        _product_or_404(db, body.product_id)

        # Prices are validated before a single row is written, so a typo in the
        # third colour cannot leave the first two already repriced.
        wanted = {}
        for item in body.items:
            wanted[int(item.color_id)] = _validate_retail(item.price)

        current = db.execute(
            text(
                """
                SELECT color_id, product_id, name, price, original_price
                FROM product_colors
                WHERE color_id IN :cids
                """
            ).bindparams(bindparam("cids", expanding=True)),
            {"cids": list(wanted)},
        ).mappings().all()
        found = {row["color_id"]: row for row in current}

        missing = [cid for cid in wanted if cid not in found]
        if missing:
            raise HTTPException(
                status_code=404, detail=f"Colour variant not found: {missing[0]}"
            )
        # A colour id belonging to a different device would silently reprice a
        # product nobody was looking at.
        stray = [cid for cid, row in found.items() if row["product_id"] != body.product_id]
        if stray:
            raise HTTPException(
                status_code=400,
                detail="Colour variant does not belong to this product",
            )

        now = _now()
        by = user.get("sub") if isinstance(user, dict) else None
        changed = 0
        for color_id, new_price in wanted.items():
            old_price = _money(found[color_id]["price"])
            if Decimal(new_price) == Decimal(str(old_price)).quantize(Decimal("0.01")):
                continue
            db.execute(
                text("UPDATE product_colors SET price = :price WHERE color_id = :cid"),
                {"price": new_price, "cid": color_id},
            )
            db.execute(
                text(
                    """
                    INSERT INTO retail_price_audit
                        (product_id, color_id, old_price, new_price, updated_by, created_at)
                    VALUES (:pid, :cid, :old, :new, :by, :now)
                    """
                ),
                {
                    "pid": body.product_id,
                    "cid": color_id,
                    "old": str(old_price),
                    "new": new_price,
                    "by": by,
                    "now": now,
                },
            )
            changed += 1

        # Nothing moved — don't ring every dashboard for a no-op save.
        version = _bump_version(db) if changed else _read_version(db)
        db.commit()
        if changed:
            notify_price_change(version)

        return {
            "product_id": body.product_id,
            "changed": changed,
            "retail": _fetch_retail(db, [body.product_id]).get(body.product_id, []),
            "version": version,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("pricing: retail update failed")
        raise HTTPException(status_code=500, detail=f"Could not save retail price: {exc}")
    finally:
        db.close()


@router.post("/entries")
def create_entry(body: EntryBody, user=Depends(require_pricing_edit)):
    """Add a price slab. One slab per (product, MOQ) — a repeat MOQ is a 409."""
    db = SessionLocal()
    try:
        _ensure_table(db)
        product = _product_or_404(db, body.product_id)
        moq, lo, hi = _validate(body.moq, body.min_price, body.max_price)

        clash = db.execute(
            text("SELECT id FROM wholesale_price WHERE product_id = :pid AND moq = :moq"),
            {"pid": body.product_id, "moq": moq},
        ).first()
        if clash:
            raise HTTPException(
                status_code=409, detail=f"A price for MOQ {moq} already exists on this product"
            )

        now = _now()
        db.execute(
            text(
                """
                INSERT INTO wholesale_price
                    (product_id, sku_id, moq, min_price, max_price, updated_by, created_at, updated_at)
                VALUES (:pid, :sku, :moq, :lo, :hi, :by, :now, :now)
                """
            ),
            {
                "pid": body.product_id,
                # SKU is denormalised from products so the price book reads
                # standalone; the request may override it for SKU variants.
                "sku": (body.sku_id or product["sku_id"] or "")[:100] or None,
                "moq": moq,
                "lo": lo,
                "hi": hi,
                "by": (user.get("sub") if isinstance(user, dict) else None),
                "now": now,
            },
        )
        entry_id = db.execute(text("SELECT LAST_INSERT_ID()")).scalar()
        version = _bump_version(db)
        db.commit()
        notify_price_change(version)
        return {**_slab_payload(_fetch_slab(db, entry_id)), "version": version}
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: create failed")
        raise HTTPException(status_code=500, detail=f"Could not save price: {exc}")
    finally:
        db.close()


@router.put("/entries/{entry_id}")
def update_entry(entry_id: int, body: EntryPatch, user=Depends(require_pricing_edit)):
    """Update MOQ and/or the price band on an existing slab."""
    db = SessionLocal()
    try:
        _ensure_table(db)
        current = _fetch_slab(db, entry_id)
        if not current:
            raise HTTPException(status_code=404, detail="Price entry not found")

        moq, lo, hi = _validate(
            body.moq if body.moq is not None else current["moq"],
            body.min_price if body.min_price is not None else current["min_price"],
            body.max_price if body.max_price is not None else current["max_price"],
        )

        if moq != current["moq"]:
            clash = db.execute(
                text(
                    "SELECT id FROM wholesale_price "
                    "WHERE product_id = :pid AND moq = :moq AND id <> :id"
                ),
                {"pid": current["product_id"], "moq": moq, "id": entry_id},
            ).first()
            if clash:
                raise HTTPException(
                    status_code=409,
                    detail=f"A price for MOQ {moq} already exists on this product",
                )

        db.execute(
            text(
                """
                UPDATE wholesale_price
                SET moq = :moq, min_price = :lo, max_price = :hi,
                    updated_by = :by, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "moq": moq,
                "lo": lo,
                "hi": hi,
                "by": (user.get("sub") if isinstance(user, dict) else None),
                "now": _now(),
                "id": entry_id,
            },
        )
        version = _bump_version(db)
        db.commit()
        notify_price_change(version)
        return {**_slab_payload(_fetch_slab(db, entry_id)), "version": version}
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: update failed")
        raise HTTPException(status_code=500, detail=f"Could not update price: {exc}")
    finally:
        db.close()


@router.delete("/entries/{entry_id}")
def delete_entry(entry_id: int, _=Depends(require_pricing_edit)):
    db = SessionLocal()
    try:
        _ensure_table(db)
        result = db.execute(
            text("DELETE FROM wholesale_price WHERE id = :id"), {"id": entry_id}
        )
        if result.rowcount == 0:
            db.rollback()
            raise HTTPException(status_code=404, detail="Price entry not found")
        version = _bump_version(db)
        db.commit()
        notify_price_change(version)
        return {"ok": True, "id": entry_id, "version": version}
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: delete failed")
        raise HTTPException(status_code=500, detail=f"Could not delete price: {exc}")
    finally:
        db.close()
