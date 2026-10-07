"""
services/shipment_tracker.py
────────────────────────────
One table, `shipment_tracking`, holding every parcel we pushed to a courier for
120 days, kept current by polling the couriers' track APIs. It is what the
Shipments page lists and where the two staff alerts come from:

  * DELAYED — courier's own EDD is more than a day gone and the parcel is not
    delivered. Purely a function of our row (edd + 1 day < now), no courier call.
  * NDR     — at least one delivery attempt failed. Delhivery: DispatchCount >= 1
    while still undelivered; Ekart: attempts / ndrStatus / an "undelivered"
    status text.

orders.delivery_status never moves past SHIPPED (no courier writes back), so this
table is the only place delivered / RTO / stuck is knowable.

Why polling and not a webhook: neither courier offers a push we can self-enable
(both go through their integration desks), and Delhivery's webhook payload has
no EDD or DispatchCount, so a track call per parcel stays either way. Cost is
small — Delhivery tracks 50 AWBs per call (verified live), Ekart's track is
public and the in-flight set is ~100–300 parcels — and terminal rows are never
polled again. `apply_patch` takes a courier-shaped patch, so a webhook receiver
can feed it later and the interval can stretch to hours.

Live fields this is built on (probed 2026-09-12): Delhivery `Status.StatusType`
UD/DL/RT, `DispatchCount`, `ExpectedDeliveryDate`, `DeliveryDate`,
`RTOStartedDate`; Ekart `status`, `edd` (absent until pickup), `attempts`,
`ndrStatus` (both absent on most shipments — read as 0 / ""); attempts are
counted from "Out for Delivery" scans in `details` instead.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text

from database import SessionLocal

logger = logging.getLogger(__name__)

POLL_MINUTES = int(os.getenv("SHIPMENT_POLL_MINUTES", "30") or 30)
RETENTION_DAYS = int(os.getenv("SHIPMENT_RETENTION_DAYS", "120") or 120)
# First run only enrols this far back: older undelivered parcels are dead history
# whose NDR push would be noise. Everything enrolled then lives RETENTION_DAYS.
SEED_DAYS = int(os.getenv("SHIPMENT_SEED_DAYS", "30") or 30)
DELAY_GRACE = timedelta(days=1)
# Delhivery's track call takes comma-separated waybills; 50 answered cleanly live.
DELHIVERY_BATCH = 50
# An AWB the courier stops answering for (typo'd manually, other account) is not
# re-asked forever.
MAX_POLL_MISSES = 5

ACTIVE_STATES = ("in_transit", "ndr")

_TABLE_READY = False
_TASK: Optional[asyncio.Task] = None

# ── schema ────────────────────────────────────────────────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS shipment_tracking (
  order_id          VARCHAR(30)  NOT NULL PRIMARY KEY,
  courier           VARCHAR(20)  NOT NULL,
  awb               VARCHAR(50)  NOT NULL,
  shipped_at        DATETIME     NOT NULL,
  state             VARCHAR(12)  NOT NULL DEFAULT 'in_transit',
  status            VARCHAR(80)  NULL,
  last_scan         VARCHAR(255) NULL,
  last_scan_at      DATETIME     NULL,
  edd               DATETIME     NULL,
  attempts          SMALLINT     NOT NULL DEFAULT 0,
  ndr_reason        VARCHAR(255) NULL,
  delivered_at      DATETIME     NULL,
  notified_delay_at DATETIME     NULL,
  notified_ndr_at   DATETIME     NULL,
  handled_at        DATETIME     NULL,
  poll_misses       TINYINT      NOT NULL DEFAULT 0,
  polled_at         DATETIME     NULL,
  KEY idx_shipment_state (state, shipped_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# Which courier an AWB belongs to, from its shape — not from courier_partner,
# which is NULL on every manually typed AWB (live: an Ekart LUAP… id sat under
# NULL and would have been asked of Delhivery). Delhivery waybills are 11–14
# digits; Ekart tracking ids are four letters + ten digits. Anything else —
# "By Hand mubin", "Self collect", a Z… number from some other carrier — is not
# ours to poll and is never enrolled.
_COURIER_FROM_AWB_SQL = """
    CASE WHEN TRIM(o.awb_number) REGEXP '^[0-9]{11,14}$'        THEN 'delhivery'
         WHEN TRIM(o.awb_number) REGEXP '^[A-Za-z]{4}[0-9]{10}$' THEN 'ekart'
    END
"""

# delivery_status is restricted to the values our own push/AWB routes write:
# Wix-synced rows ("processing", "pending", "delivered") carry a Wix AWB and an
# updated_at that any later edit bumps, so a date window alone drags in
# years-old orders.
_ENROL_SQL = f"""
INSERT IGNORE INTO shipment_tracking (order_id, courier, awb, shipped_at)
SELECT o.order_id, {_COURIER_FROM_AWB_SQL}, TRIM(o.awb_number), COALESCE(o.updated_at, o.created_at)
  FROM orders o
 WHERE {_COURIER_FROM_AWB_SQL} IS NOT NULL
   AND UPPER(o.delivery_status) IN ('SHIPPED', 'INTRANSIT', 'NOT_SHIPPED')
   AND COALESCE(o.updated_at, o.created_at) >= :since
"""

# "Delayed" is derived, never stored: the same expression serves the list, the
# summary counts and the notifier, so the three cannot disagree.
DELAYED_SQL = (
    "(s.state IN ('in_transit','ndr') AND s.edd IS NOT NULL "
    "AND s.edd + INTERVAL 1 DAY < NOW())"
)

# An order is in RTO only while the AWB that went back is still its AWB: keying
# a new one is a re-dispatch, and the order leaves RTO that instant.
RTO_SQL = (
    "EXISTS (SELECT 1 FROM shipment_tracking s WHERE s.order_id = o.order_id "
    "AND s.state = 'rto' AND s.awb = TRIM(o.awb_number))"
)
RTO_TAG = "[RTO]"

# A row whose AWB the order no longer carries tracks a dead shipment (cancelled
# and re-pushed, or re-dispatched after RTO). Dropping it lets _ENROL_SQL pick up
# the new AWB — INSERT IGNORE on order_id would otherwise skip it forever.
_STALE_SQL = """
DELETE FROM shipment_tracking
 WHERE EXISTS (SELECT 1 FROM orders o
                WHERE o.order_id = shipment_tracking.order_id
                  AND TRIM(o.awb_number) NOT IN ('', 'To be assigned')
                  AND TRIM(o.awb_number) <> shipment_tracking.awb)
"""

_PATCH_COLUMNS = (
    "state", "status", "last_scan", "last_scan_at", "edd",
    "attempts", "ndr_reason", "delivered_at",
)


def ensure_table(db=None) -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    own = db is None
    db = db or SessionLocal()
    try:
        db.execute(text(_DDL))
        db.commit()
        _TABLE_READY = True
    finally:
        if own:
            db.close()


# ── classification (pure; pinned by tests/test_shipment_tracker.py) ──────────
def _dt(value) -> Optional[datetime]:
    """Delhivery stamps look like 2026-09-12T04:56:28.71 — a fraction of 1–6
    digits that fromisoformat rejects — so parse the first 19 chars only."""
    if not value:
        return None
    s = str(value).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[: len("2026-09-12T04:56:28")], fmt)
        except ValueError:
            continue
    return None


def _clip(value, n: int) -> Optional[str]:
    s = " ".join(str(value or "").split())
    return s[:n] if s else None


def classify_delhivery(shipment: dict) -> dict:
    """Column patch from one `ShipmentData[i].Shipment` object."""
    st = shipment.get("Status") or {}
    stype = str(st.get("StatusType") or "").upper()
    status = str(st.get("Status") or "").strip()
    instr = str(st.get("Instructions") or "").strip()
    location = str(st.get("StatusLocation") or "").strip()
    attempts = int(shipment.get("DispatchCount") or 0)
    delivered_at = _dt(shipment.get("DeliveryDate"))
    blob = f"{status} {instr}".lower()

    if stype == "DL" or delivered_at:
        state = "delivered"
    elif stype == "RT" or shipment.get("RTOStartedDate"):
        state = "rto"
    elif "cancel" in blob:
        state = "cancelled"            # "Not Picked" + "Seller cancelled the order"
    # DispatchCount ticks when the parcel goes OUT for delivery, so while the
    # status is still "Dispatched" the attempt is in progress, not failed.
    elif attempts >= 1 and status.lower() != "dispatched":
        state = "ndr"
    else:
        state = "in_transit"

    return {
        "state": state,
        "status": _clip(status, 80),
        "last_scan": _clip(" · ".join(p for p in (instr or status, location) if p), 255),
        "last_scan_at": _dt(st.get("StatusDateTime")),
        "edd": _dt(shipment.get("ExpectedDeliveryDate") or shipment.get("PromisedDeliveryDate")),
        "attempts": attempts,
        "ndr_reason": _clip(instr, 255) if state == "ndr" else None,
        "delivered_at": delivered_at,
    }


_EKART_NDR = re.compile(r"undeliver|not deliver|attempt|refus|unavailable|\bndr\b")


def classify_ekart(track: dict) -> dict:
    """Column patch from the normalised output of routes.ekart.track_shipment."""
    status = str(track.get("status") or "").strip()
    low = status.lower()
    ndr = str(track.get("ndr_status") or "").strip()
    timeline = track.get("timeline") or [{}]
    latest = timeline[0]
    last_at = _dt(latest.get("date"))
    # Ekart's `attempts` field never arrives (0 on all 168 live rows), but its
    # timeline logs one "Out for Delivery" scan per attempt — the same event
    # Delhivery's DispatchCount counts. Verified on live NDR and delivered
    # parcels 2026-09-15.
    ofd_scans = sum(1 for e in timeline if str(e.get("status") or "").lower().startswith("out for delivery"))
    attempts = max(int(track.get("attempts") or 0), ofd_scans)
    out_for_delivery = low.startswith("out for delivery")

    if low.startswith("delivered"):
        state = "delivered"
    elif "rto" in low or "return" in low:
        state = "rto"
    elif "cancel" in low:
        state = "cancelled"
    # Same rule as Delhivery's "Dispatched": while the parcel is out on a
    # (re)attempt nothing has failed yet, whatever the earlier scans say.
    elif not out_for_delivery and (ndr or attempts >= 1 or _EKART_NDR.search(low)):
        state = "ndr"
    else:
        state = "in_transit"

    return {
        "state": state,
        "status": _clip(status, 80),
        "last_scan": _clip(" · ".join(p for p in (status, latest.get("location")) if p), 255),
        "last_scan_at": last_at,
        "edd": _dt(track.get("expected_date")),
        "attempts": attempts,
        "ndr_reason": _clip(ndr or latest.get("remark") or status, 255) if state == "ndr" else None,
        "delivered_at": last_at if state == "delivered" else None,
    }


def is_delayed(state: str, edd: Optional[datetime], now: Optional[datetime] = None) -> bool:
    """Python twin of DELAYED_SQL, for the notifier."""
    if state not in ACTIVE_STATES or not edd:
        return False
    return edd + DELAY_GRACE < (now or datetime.now())


# ── writing ───────────────────────────────────────────────────────────────────
def apply_patch(db, row: dict, patch: dict) -> bool:
    """Write a classify() patch over its row. True when a tracked column moved.

    polled_at is stamped either way; a changed row also resets poll_misses,
    since the courier evidently still knows the AWB.
    """
    changed = any(row.get(col) != patch.get(col) for col in _PATCH_COLUMNS)
    sets = ", ".join(f"{col} = :{col}" for col in _PATCH_COLUMNS)
    db.execute(
        text(
            f"UPDATE shipment_tracking SET {sets}, poll_misses = 0, polled_at = :now "
            "WHERE order_id = :order_id"
        ),
        {**{col: patch.get(col) for col in _PATCH_COLUMNS}, "now": datetime.now(), "order_id": row["order_id"]},
    )
    db.commit()
    return changed


def rto_remark(remark: Optional[str], rto: bool) -> Optional[str]:
    """The bulk remark with the RTO tag added or stripped; the desk's own note is kept."""
    note = (remark or "").strip()
    if note.startswith(RTO_TAG):
        note = note[len(RTO_TAG):].strip()
    return (f"{RTO_TAG} {note}".strip()[:255] if rto else note) or None


def sync_redispatch(db) -> int:
    """Drop tracking rows for replaced AWBs and keep bulk remarks' RTO tag in step.

    Run by the poller and by the manual AWB edit, so a re-dispatch clears the
    tag the moment staff key the new AWB. Returns how many remarks changed.
    """
    ensure_table(db)
    db.execute(text(_STALE_SQL))
    rows = db.execute(
        text(
            f"SELECT o.order_id, o.bulk_remark, {RTO_SQL} AS rto FROM orders o "
            "WHERE o.bulk_po IS NOT NULL AND o.bulk_po <> '' "
            f"AND ({RTO_SQL} OR o.bulk_remark LIKE :tag)"
        ),
        {"tag": RTO_TAG + "%"},
    ).all()
    changed = 0
    for order_id, remark, rto in rows:
        new = rto_remark(remark, bool(rto))
        if new != remark:
            db.execute(
                text("UPDATE orders SET bulk_remark = :r WHERE order_id = :oid"),
                {"r": new, "oid": order_id},
            )
            changed += 1
    db.commit()
    return changed


def _record_miss(db, order_id: str) -> None:
    db.execute(
        text(
            # MySQL applies SET clauses left to right, so state must read
            # poll_misses BEFORE the increment beside it.
            "UPDATE shipment_tracking "
            "   SET state = IF(poll_misses + 1 >= :cap AND state IN ('in_transit','ndr'), 'unknown', state), "
            "       poll_misses = poll_misses + 1, polled_at = :now "
            " WHERE order_id = :order_id"
        ),
        {"now": datetime.now(), "cap": MAX_POLL_MISSES, "order_id": order_id},
    )
    db.commit()


# ── staff alerts ──────────────────────────────────────────────────────────────
def _customer_name(db, order_id: str) -> str:
    row = db.execute(
        text(
            "SELECT COALESCE(NULLIF(c.name,''), NULLIF(oc.name,''), '') FROM orders o "
            "LEFT JOIN customer c ON c.customer_id = o.customer_id "
            "LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id "
            "WHERE o.order_id = :oid"
        ),
        {"oid": order_id},
    ).scalar()
    return str(row or "").strip()


async def _notify(db, row: dict, patch: dict, kind: str) -> bool:
    """Push once per shipment per kind. The UPDATE is the claim: two workers
    reaching the same row in the same second cannot both get rowcount 1."""
    from services.web_push_service import is_web_push_configured, send_push_to_all

    # Without keys nothing can be delivered, so nothing is claimed either: an
    # environment that cannot push (a local run against the live DB) must not
    # mark alerts as sent and silence them for the one that can.
    if not is_web_push_configured():
        return False

    col = f"notified_{kind}_at"
    claimed = db.execute(
        text(f"UPDATE shipment_tracking SET {col} = :now WHERE order_id = :oid AND {col} IS NULL"),
        {"now": datetime.now(), "oid": row["order_id"]},
    ).rowcount
    db.commit()
    if claimed != 1:
        return False

    from services.courier_tracking import COURIERS

    label = COURIERS.get(row["courier"], {}).get("label", row["courier"])
    if kind == "delay":
        late = datetime.now() - patch["edd"]
        title = f"⏰ {late.days} day{'s' if late.days != 1 else ''} late: {row['order_id']} · {label}"
    else:
        title = f"⚠️ NDR: {row['order_id']} — {patch.get('ndr_reason') or 'delivery attempt failed'}"
    body = " · ".join(p for p in (_customer_name(db, row["order_id"]), patch.get("last_scan")) if p)
    payload = {
        "type": "shipment_alert",
        "kind": "shipment",
        "order_id": row["order_id"],
        "title": title,
        "body": body or f"AWB {row['awb']}",
        "tag": f"shipment-{row['order_id']}",
        "url": f"/?page=shipments&shipment={row['order_id']}",
    }
    # pywebpush is blocking; keep it off the event loop that runs the API.
    result = await asyncio.get_running_loop().run_in_executor(None, send_push_to_all, payload)
    logger.info("shipments: %s push for %s → %s", kind, row["order_id"], result)
    return True


# ── polling ───────────────────────────────────────────────────────────────────
async def _poll_delhivery(db, rows: list[dict]) -> list[tuple[dict, dict]]:
    from routes import delhivery as dlv

    out = []
    for i in range(0, len(rows), DELHIVERY_BATCH):
        chunk = rows[i : i + DELHIVERY_BATCH]
        by_awb = {r["awb"]: r for r in chunk}
        try:
            r = await dlv._get(
                f"{dlv.BASE_URL}/api/v1/packages/json/",
                params={"waybill": ",".join(by_awb)},
            )
            data = r.json() if r.status_code == 200 else {}
        except Exception as exc:
            logger.warning("shipments: Delhivery track batch failed: %s", exc)
            continue
        seen = set()
        for entry in data.get("ShipmentData") or []:
            shipment = entry.get("Shipment") or {}
            row = by_awb.get(str(shipment.get("AWB") or "").strip())
            if row:
                seen.add(row["awb"])
                out.append((row, classify_delhivery(shipment)))
        for awb, row in by_awb.items():
            if awb not in seen:
                _record_miss(db, row["order_id"])
    return out


async def _poll_ekart(db, rows: list[dict]) -> list[tuple[dict, dict]]:
    from routes import ekart as ekt

    out = []
    for row in rows:
        try:
            out.append((row, classify_ekart(await ekt.track_shipment(row["awb"]))))
        except Exception as exc:
            logger.warning("shipments: Ekart track failed for %s: %s", row["awb"], exc)
            _record_miss(db, row["order_id"])
        await asyncio.sleep(0.2)
    return out


async def run_once(*, notify: bool = True) -> dict:
    db = SessionLocal()
    try:
        ensure_table(db)
        enrolled = db.execute(
            text(_ENROL_SQL), {"since": datetime.now() - timedelta(days=SEED_DAYS)}
        ).rowcount
        db.commit()

        rows = [
            dict(r)
            for r in db.execute(
                text(
                    "SELECT order_id, courier, awb, shipped_at, state, status, last_scan, "
                    "last_scan_at, edd, attempts, ndr_reason, delivered_at "
                    "FROM shipment_tracking WHERE state IN ('in_transit','ndr')"
                )
            ).mappings()
        ]
        results = await _poll_delhivery(db, [r for r in rows if r["courier"] == "delhivery"])
        results += await _poll_ekart(db, [r for r in rows if r["courier"] == "ekart"])

        changed = pushed = 0
        for row, patch in results:
            if apply_patch(db, row, patch):
                changed += 1
            if not notify:
                continue
            if patch["state"] == "ndr" and await _notify(db, row, patch, "ndr"):
                pushed += 1
            if is_delayed(patch["state"], patch["edd"]) and await _notify(db, row, patch, "delay"):
                pushed += 1
        # After the patches, so a parcel that turned RTO this cycle is tagged now.
        changed += sync_redispatch(db)

        pruned = db.execute(
            text("DELETE FROM shipment_tracking WHERE shipped_at < :cutoff"),
            {"cutoff": datetime.now() - timedelta(days=RETENTION_DAYS)},
        ).rowcount
        db.commit()
    finally:
        db.close()

    if changed:
        # One relay event per cycle: open Shipments pages refetch over the
        # existing /orders/ws; the Orders table ignores this action.
        from routes.orders import notify_order_change

        notify_order_change(None, "shipment")

    stats = {
        "enrolled": enrolled, "polled": len(rows), "answered": len(results),
        "changed": changed, "pushed": pushed, "pruned": pruned,
    }
    logger.info("shipments: poll %s", stats)
    return stats


async def _loop() -> None:
    from services.freight_sync import _single_runner

    while True:
        try:
            with _single_runner("fol_shipment_tracker") as mine:
                if mine:
                    await run_once()
        except Exception:
            logger.exception("shipments: poll failed")
        await asyncio.sleep(POLL_MINUTES * 60)


def start_shipment_tracker() -> None:
    global _TASK
    if _TASK and not _TASK.done():
        return
    _TASK = asyncio.create_task(_loop())
    logger.info("shipments: tracker scheduled every %s min", POLL_MINUTES)
